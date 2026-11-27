"""The ingestion pipeline, end to end.

    extract ──► clean ──► dedup ──► redact ──► chunk ──► embed ──► store
    (PDF/OCR,                (exact +   (PII)                 (dense +   (Qdrant,
     EBCDIC,                  near)                            sparse)    idempotent)
     DB2)
            every step reports into data/out/report.json + review_queue.csv
"""

from __future__ import annotations

import csv
import hashlib
import json
import sqlite3
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from pathlib import Path
from statistics import mean
from typing import Any

from .chunking import chunk_unit
from .clean import clean_pages
from .config import Settings
from .dedup import MinHasher, content_hash, near_duplicate_pairs
from .embed import make_embedder
from .metadata import detect_date
from .models import Unit
from .pii import Redactor
from .records import customer_units, note_units
from .sources.copybook import Copybook, to_jsonable
from .sources.db2 import TableSpec, iter_rows
from .sources.ebcdic import iter_records
from .sources.pdf import PageResult, PdfResult, extract_pdf, worker_init
from .state import State
from .store import VectorStore


# Bump EXTRACT_VERSION when OCR/PDF extraction changes (forces re-OCR: expensive).
# Bump TRANSFORM_VERSION when cleaning, serialisation or chunking changes (cheap:
# reuses cached extractions). Fingerprints and watermarks include it, otherwise a
# code change would silently NOT reach data that was already ingested.
EXTRACT_VERSION = "1"
TRANSFORM_VERSION = "3"


@dataclass
class Report:
    started: float = field(default_factory=time.time)
    counts: dict[str, int] = field(default_factory=dict)
    pages: list[dict] = field(default_factory=list)
    review: list[dict] = field(default_factory=list)  # pages a human should look at
    data_quality: list[dict] = field(default_factory=list)  # mainframe fields that failed to decode
    duplicates: list[dict] = field(default_factory=list)
    failures: list[dict] = field(default_factory=list)

    def bump(self, key: str, n: int = 1) -> None:
        self.counts[key] = self.counts.get(key, 0) + n


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


# ----------------------------------------------------------------- PDFs -----
def _pdf_unit(sid: str, path: Path, res: PdfResult, report: Report, low_conf: float) -> tuple[Unit, float]:
    ocr_idx = {i for i, p in enumerate(res.pages) if p.method == "ocr"}
    text = clean_pages([p.text for p in res.pages], ocr_idx)
    quality = mean(p.confidence for p in res.pages) if res.pages else 0.0
    for p in res.pages:
        row = {"source_id": sid, "page": p.number, "method": p.method, "confidence": p.confidence,
               "skew": p.skew_degrees, "rotated": p.rotated, "tables": p.tables}
        report.pages.append(row)
        report.bump(f"pages_{p.method}")
        if p.method == "ocr" and p.confidence < low_conf:
            report.review.append({**row, "reason": f"OCR confidence {p.confidence} < {low_conf}"})
    when = detect_date(text, path.name)
    first_line = next((l for l in text.splitlines() if l.strip()), res.title)
    return Unit(
        source_id=sid, kind="pdf", title=first_line.strip()[:120], text=text,
        metadata={"path": str(path), "date": when.isoformat() if when else None, "year": when.year if when else None,
                  "pages": len(res.pages), "ocr_pages": len(ocr_idx), "quality": round(quality, 1)},
    ), quality


def _cache_path(s: Settings, file_hash: str) -> Path:
    return s.out_dir / "extract_cache" / f"{file_hash}-e{EXTRACT_VERSION}.json"


def _load_cached(path: Path) -> PdfResult:
    data = json.loads(path.read_text())
    return PdfResult(path=data["path"], title=data["title"], pages=[PageResult(**p) for p in data["pages"]])


def extract_pdfs(s: Settings, state: State, report: Report, log) -> list[tuple[Unit, str, float]]:
    root = s.raw_dir / "pdfs"
    todo, cached = [], []
    for path in sorted(root.rglob("*.pdf")):
        file_hash = file_sha256(path)
        sid, fp = f"pdf:{path.relative_to(root).as_posix()}", f"t{TRANSFORM_VERSION}:{file_hash}"
        if state.is_current(sid, fp):
            report.bump("pdf_unchanged_skipped")  # incremental: nothing to do at all
        elif _cache_path(s, file_hash).exists():
            cached.append((sid, path, fp, file_hash))  # only the transform changed: no re-OCR
        else:
            todo.append((sid, path, fp, file_hash))
    log(f"PDFs: {len(todo)} to extract with {s.workers} workers, {len(cached)} from the extraction cache")
    results: list[tuple[str, Path, str, PdfResult | Exception]] = []
    for sid, path, fp, h in cached:
        results.append((sid, path, fp, _load_cached(_cache_path(s, h))))
        report.bump("pdf_extract_cache_hits")
    with ProcessPoolExecutor(max_workers=s.workers, initializer=worker_init) as pool:
        futures = {pool.submit(extract_pdf, p, s.ocr_dpi, s.ocr_lang, s.low_confidence): (sid, p, fp, h) for sid, p, fp, h in todo}
        for fut in as_completed(futures):
            sid, path, fp, h = futures[fut]
            try:
                res = fut.result()
                _cache_path(s, h).parent.mkdir(parents=True, exist_ok=True)
                _cache_path(s, h).write_text(json.dumps(asdict(res)))
                results.append((sid, path, fp, res))
            except Exception as e:
                results.append((sid, path, fp, e))
    out = []
    for sid, path, fp, res in sorted(results, key=lambda r: r[0]):
        try:
            if isinstance(res, Exception):
                raise res
            unit, quality = _pdf_unit(sid, path, res, report, s.low_confidence)
        except Exception as e:  # one bad file must never stop the batch: dead-letter it
            state.record(sid, "pdf", fp, "failed", detail=f"{type(e).__name__}: {e}")
            report.failures.append({"source_id": sid, "error": str(e)})
            continue
        if not unit.text.strip():  # blank scans, cover sheets: nothing to index
            state.record(sid, "pdf", fp, "empty", detail="no text after OCR/cleaning")
            report.bump("pdf_empty")
            continue
        out.append((unit, fp, quality))
        log(f"  {sid}: {unit.metadata['pages']} pages ({unit.metadata['ocr_pages']} OCR), quality {quality:.0f}")
    return out


def deduplicate(candidates: list[tuple[Unit, str, float]], s: Settings, state: State, store: VectorStore, report: Report) -> list[tuple[Unit, str, float]]:
    """Keep ONE best copy per group of (near-)duplicates: born-digital beats a scan,
    a sharp scan beats a fax. Also compares against documents from earlier runs."""
    hasher = MinHasher()
    known = state.signatures()  # source_id -> (signature, quality, content_hash)
    new = {u.source_id: (hasher.signature(u.text), q, content_hash(u.text)) for u, _, q in candidates}
    everything = {**known, **new}

    # Union-find over exact-hash matches and LSH near-duplicate pairs.
    parent = {sid: sid for sid in everything}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    by_hash: dict[str, str] = {}
    for sid, (_, _, h) in everything.items():
        if h in by_hash:
            parent[find(sid)] = find(by_hash[h])
        by_hash.setdefault(h, sid)
    for a, b, sim in near_duplicate_pairs({k: v[0] for k, v in everything.items()}, threshold=s.near_dup_threshold):
        parent[find(a)] = find(b)

    groups: dict[str, list[str]] = {}
    for sid in everything:
        groups.setdefault(find(sid), []).append(sid)

    losers: set[str] = set()
    for members in groups.values():
        if len(members) < 2:
            continue
        best = max(members, key=lambda m: (everything[m][1], -len(m), m))
        for m in members:
            if m == best:
                continue
            losers.add(m)
            report.duplicates.append({"dropped": m, "kept": best, "similarity": round(float((everything[m][0] == everything[best][0]).mean()), 3)})
            if m in known and m not in new:  # an older, worse copy was indexed before: remove it now
                store.delete_source(m)
                state.drop_signature(m)
                state.record(m, "pdf", "-", "duplicate", detail=f"duplicate of {best}")

    kept = []
    for unit, fp, q in candidates:
        if unit.source_id in losers:
            best = next(d["kept"] for d in report.duplicates if d["dropped"] == unit.source_id)
            state.record(unit.source_id, "pdf", fp, "duplicate", detail=f"duplicate of {best}")
            report.bump("pdf_duplicates")
        else:
            kept.append((unit, fp, q))
            sig, q2, h = new[unit.source_id]
            state.save_signature(unit.source_id, sig, q2, h)
    return kept


# ------------------------------------------------------------ mainframe -----
def extract_mainframe(s: Settings, report: Report, log) -> list[Unit]:
    mf = s.raw_dir / "mainframe"
    if not (mf / "CUSTMAST.DAT").exists():
        return []
    # REDEFINES needs a business rule: which address layout applies to this record?
    customers_cb = Copybook.from_file(mf / "CUSTMAST.cpy", codepage=s.codepage,
                                      redefines_rules={"CUST-ADDRESS-FOREIGN": lambda r: r.get("CUST-ADDR-TYPE") == "F"})
    txn_cb = Copybook.from_file(mf / "TXNHIST.cpy", codepage=s.codepage)

    def decode_all(cb: Copybook, path: Path, recfm: str) -> list[dict[str, Any]]:
        rows = []
        for n, raw in enumerate(iter_records(path, recfm, cb.lrecl), 1):
            rec, problems = cb.decode(raw)
            if problems:  # quarantine the FIELD, keep the record, tell a human
                report.data_quality.append({"file": path.name, "record_no": n, "problems": problems, "record": to_jsonable(rec)})
            rows.append(rec)
        report.bump(f"records_{path.stem.lower()}", len(rows))
        return rows

    customers = decode_all(customers_cb, mf / "CUSTMAST.DAT", "FB")
    txns = decode_all(txn_cb, mf / "TXNHIST.DAT", "VB")
    log(f"Mainframe: {len(customers)} customers, {len(txns)} transactions, {len(report.data_quality)} records with bad fields")
    return customer_units(customers, txns)


def extract_db2(s: Settings, state: State, report: Report, log) -> tuple[list[Unit], str | None]:
    db = s.raw_dir / "db2" / "loan_notes.sqlite"
    if not db.exists():
        return [], None
    spec = TableSpec(table="LOAN_NOTES", key="NOTE_ID", updated_column="UPDATED_TS",
                     columns=["NOTE_ID", "CUST_ID", "AGENT", "CREATED_TS", "UPDATED_TS", "NOTE_TEXT"])
    since = state.get_watermark(f"db2.loan_notes@t{TRANSFORM_VERSION}")
    with sqlite3.connect(db) as conn:  # production: ibm_db_dbi.connect(...) + dialect="db2"
        rows = list(iter_rows(conn, spec, dialect="sqlite", since=since, batch_size=200))
    log(f"DB2: {len(rows)} new/changed notes since watermark {since or '(first run)'}")
    report.bump("db2_rows", len(rows))
    new_mark = max((r["UPDATED_TS"] for r in rows), default=since)
    return note_units(rows), new_mark


# -------------------------------------------------------------- the run -----
def run(s: Settings | None = None, log=print) -> Report:
    s = s or Settings()
    s.out_dir.mkdir(parents=True, exist_ok=True)
    report, state = Report(), State(s.state_db)
    embedder = make_embedder(s)
    store = VectorStore(s, embedder.dim)
    redactor = Redactor(s.pii_key)

    try:
        pdf_units = deduplicate(extract_pdfs(s, state, report, log), s, state, store, report)
        work: list[tuple[Unit, str]] = [(u, fp) for u, fp, _ in pdf_units]

        for unit in extract_mainframe(s, report, log):
            fp = f"t{TRANSFORM_VERSION}:{content_hash(unit.text)}"  # per-entity: only changed customers re-embed
            if state.is_current(unit.source_id, fp):
                report.bump("records_unchanged_skipped")
            else:
                work.append((unit, fp))

        notes, watermark = extract_db2(s, state, report, log)
        work += [(u, f"t{TRANSFORM_VERSION}:{content_hash(u.text)}") for u in notes]

        # Redact -> chunk -> embed -> store, in bounded batches of sources.
        for i in range(0, len(work), 50):
            batch = work[i:i + 50]
            chunk_lists = []
            for unit, _ in batch:
                unit.text = redactor.redact(unit.text)
                chunk_lists.append(chunk_unit(unit, s.chunk_tokens, s.overlap_tokens))
            flat = [c for cl in chunk_lists for c in cl]
            vectors = list(embedder.embed_documents([c.text for c in flat]))
            pos = 0
            for (unit, fp), chunks in zip(batch, chunk_lists):
                store.delete_source(unit.source_id)  # replace, don't append
                store.upsert(chunks, vectors[pos:pos + len(chunks)])
                pos += len(chunks)
                state.record(unit.source_id, unit.kind, fp, "done", chunks=len(chunks))
                report.bump(f"indexed_{unit.kind}")
                report.bump("chunks", len(chunks))
            log(f"Indexed {min(i + 50, len(work))}/{len(work)} sources")

        # Advance the DB2 watermark only AFTER its rows are safely stored:
        # a crash before this line means we re-read them next time (at-least-once).
        if watermark:
            state.set_watermark(f"db2.loan_notes@t{TRANSFORM_VERSION}", watermark)
        report.counts.update({f"pii_{k.lower()}": v for k, v in redactor.counts.items()})
        report.counts["points_in_store"] = store.count()
    finally:
        store.close()
    _write_report(report, s.out_dir)
    return report


def _write_report(report: Report, out: Path) -> None:
    report.counts["seconds"] = round(time.time() - report.started, 1)
    ocr = [p["confidence"] for p in report.pages if p["method"] == "ocr"]
    summary = {
        "counts": report.counts,
        "ocr_mean_confidence": round(mean(ocr), 1) if ocr else None,
        "duplicates": report.duplicates,
        "failures": report.failures,
        "data_quality": report.data_quality,
        "pages": report.pages,
    }
    (out / "report.json").write_text(json.dumps(summary, indent=2, default=str))
    with open(out / "review_queue.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["source_id", "page", "method", "confidence", "skew", "rotated", "tables", "reason"])
        w.writeheader()
        w.writerows(report.review)
