"""Command line:  uv run legacy-ingestor <command>

  samples                      generate the messy sample archive into data/raw
  ingest                       run the whole pipeline (incremental)
  search "question" [--k 5] [--mode hybrid|dense|sparse] [--kind pdf|record|note] [--year 2017]
  eval                         measure retrieval quality on data/raw/golden.jsonl
  layout  FILE.cpy             show a copybook's byte layout
  decode  FILE.DAT --copybook FILE.cpy --recfm FB|VB [--limit 3]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .config import Settings


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="legacy-ingestor", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("samples")
    sub.add_parser("ingest")
    sp = sub.add_parser("search")
    sp.add_argument("query")
    sp.add_argument("--k", type=int, default=5)
    sp.add_argument("--mode", default="hybrid", choices=["hybrid", "dense", "sparse"])
    sp.add_argument("--kind", choices=["pdf", "record", "note"])
    sp.add_argument("--year", type=int)
    sub.add_parser("eval")
    lp = sub.add_parser("layout")
    lp.add_argument("copybook", type=Path)
    dp = sub.add_parser("decode")
    dp.add_argument("data", type=Path)
    dp.add_argument("--copybook", type=Path, required=True)
    dp.add_argument("--recfm", default="FB")
    dp.add_argument("--limit", type=int, default=3)
    args = p.parse_args(argv)
    s = Settings()

    if args.cmd == "samples":
        try:
            from .samples import generate
        except ImportError:
            print("The sample generator needs the dev dependencies: uv sync --dev", file=sys.stderr)
            return 1
        generate(s.raw_dir, Path(__file__).resolve().parents[2] / "samples" / "copybooks")
        print(f"Sample archive written to {s.raw_dir}/")

    elif args.cmd == "ingest":
        from .pipeline import run

        report = run(s)
        print("\n=== Ingestion report ===")
        for k, v in sorted(report.counts.items()):
            print(f"  {k:<28} {v}")
        print(f"  {'duplicates dropped':<28} {len(report.duplicates)}")
        print(f"  {'failed sources':<28} {len(report.failures)}")
        print(f"  {'pages for human review':<28} {len(report.review)}")
        print(f"  {'records with bad fields':<28} {len(report.data_quality)}")
        print(f"Details: {s.out_dir}/report.json, {s.out_dir}/review_queue.csv")

    elif args.cmd == "search":
        from .embed import make_embedder
        from .store import VectorStore

        emb = make_embedder(s)
        store = VectorStore(s, emb.dim)
        try:
            hits = store.search(emb.embed_query(args.query), k=args.k, mode=args.mode, kind=args.kind, year=args.year)
        finally:
            store.close()
        for i, h in enumerate(hits, 1):
            meta = h.payload
            print(f"\n#{i}  score={h.score:.3f}  {meta['source_id']}  [{meta['kind']}, {meta.get('date') or 'undated'}]")
            if meta.get("section"):
                print(f"    section: {meta['section']}")
            body = " ".join(meta["body"].split())
            print(f"    {body[:300]}{'…' if len(body) > 300 else ''}")

    elif args.cmd == "eval":
        from .evaluate import evaluate

        res = evaluate(s)
        misses = res.pop("_misses")
        ranks = res.pop("_ranks")
        print(f"{'question':<62} {'sparse':>6} {'dense':>6} {'hybrid':>6}")
        for q, r in ranks.items():
            cell = lambda m: str(r.get(m) or "-")  # noqa: E731  rank of the right source, '-' = not in top 5
            print(f"{q[:61]:<62} {cell('sparse'):>6} {cell('dense'):>6} {cell('hybrid'):>6}")
        print()
        print(f"{'mode':<8} {'hit@1':>6} {'recall@5':>9} {'mrr':>6}")
        for mode, m in res.items():
            print(f"{mode:<8} {m['hit@1']:>6.2f} {m['recall@5']:>9.2f} {m['mrr']:>6.2f}")
        for mode, qs in misses.items():
            print(f"\nmissed by {mode}: " + "; ".join(qs))

    elif args.cmd == "layout":
        from .sources.copybook import layout_table, parse_copybook

        root = parse_copybook(args.copybook.read_text())
        print(layout_table(root))
        print(f"\nRecord length (LRECL): {root.size} bytes")

    elif args.cmd == "decode":
        from .sources.copybook import Copybook, to_jsonable
        from .sources.ebcdic import iter_records

        cb = Copybook.from_file(args.copybook, codepage=s.codepage)
        for n, raw in enumerate(iter_records(args.data, args.recfm, cb.lrecl)):
            if n >= args.limit:
                break
            rec, problems = cb.decode(raw)
            print(json.dumps({"record": to_jsonable(rec), "problems": problems}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
