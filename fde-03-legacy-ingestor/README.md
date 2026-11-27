# FDE Project 3: Unstructured Legacy Ingestor

OCR + mainframe connector that turns ten years of messy scanned PDFs, COBOL/EBCDIC
exports and DB2 tables into a clean, chunked, **hybrid-searchable** vector store.

> **What it proves:** you can fuel AI with the messy, unstructured reality of enterprise data.

```
 data/raw/pdfs/**        ─► text layer? ─yes─► text + tables (Markdown)
   (digital, scanned,          │no
    fax, sideways, mixed)      └──► render 300 DPI ─► clean image ─► deskew ─► Tesseract (+ confidence, + OSD)
 data/raw/mainframe/*.DAT ─► copybook ─► EBCDIC / COMP-3 / zoned / binary ─► entity cards
 data/raw/db2 (DB2 table) ─► keyset pagination + watermark ─► note cards
                               │
            clean ─► dedup (SHA-256 + MinHash/LSH) ─► PII pseudonyms ─► chunk (structure, tables, overlap, headers)
                               │
            embed: dense (bge-small) + sparse (BM25) ─► Qdrant (idempotent) ─► hybrid search (RRF)
                               │
            report.json · review_queue.csv · state.sqlite (incremental, dead-letter) · eval (hit@1, recall@5, MRR)
```

## Quick start

Needs [uv](https://docs.astral.sh/uv/) and [Tesseract](https://tesseract-ocr.github.io/) (`brew install uv tesseract`, or `apt install tesseract-ocr`).

```bash
make setup      # Python 3.12 + dependencies
make samples    # generate the messy sample archive
make ingest     # run the pipeline (re-run any time: it's incremental)
make search Q="What happens to a wire request submitted late in the afternoon?"
make eval       # sparse vs dense vs hybrid retrieval quality
make test       # 25 tests, ~10 s
make bench      # what each OCR optimisation buys
```

No local Python? Use Docker: `make docker-build docker-run`.

Measured on the sample archive (M-series Mac, 14 cores):

| | Result |
| --- | --- |
| OCR confidence, raw scan vs cleaned image | ~66 → ~94; key facts read correctly 0/5 → 5/5 |
| Text layer vs OCR per page | ~2 ms vs ~700 ms |
| Parallel OCR, 15 scans, 1 vs 14 workers | 14.8 s → 3.6 s |
| Full ingest (models cached) / re-run with no changes | ~7 s / ~1 s |
| Retrieval recall@5: sparse / dense / hybrid | 0.96 / 0.88 / **1.00** |

## Layout

```
src/legacy_ingestor/
  sources/ebcdic.py     EBCDIC, zoned, packed (COMP-3), binary; FB/VB record framing
  sources/copybook.py   COBOL copybook parser + decoder (REDEFINES, OCCURS DEPENDING ON, 88-levels)
  sources/db2.py        DB-API reader: read-only, keyset pagination, watermarks
  sources/ocr.py        image clean-up, deskew, orientation, Tesseract with confidence
  sources/pdf.py        per-page text-layer vs OCR decision, table extraction
  records.py            mainframe rows -> entity cards (codes, dates, abbreviations)
  clean.py              unicode, hyphenation, OCR digit fixes, headers/footers, reflow
  metadata.py           date detection for filtering
  pii.py                HMAC pseudonymisation (SSN, Luhn-checked cards, email, account)
  dedup.py              SHA-256 + MinHash/LSH near-duplicates
  chunking.py           structure-aware chunking with overlap, tables, contextual headers
  embed.py              dense + sparse embeddings (fastembed, local ONNX)
  store.py              Qdrant: deterministic IDs, replace-by-source, hybrid RRF search
  state.py              SQLite manifest: incremental, dead-letter, watermarks, signatures
  pipeline.py           orchestration, extraction cache, transform versioning, reports
  evaluate.py           hit@1 / recall@5 / MRR per search mode
  samples.py            the messy sample-archive generator
samples/copybooks/      CUSTMAST.cpy (FB) and TXNHIST.cpy (VB)
scripts/benchmark.py    measurements behind the table above
tests/                  25 tests incl. an end-to-end run
```

Part of the **FDE Academy** series.
