"""Measure retrieval quality instead of guessing.

For each golden question we know which source holds the answer. We report:
  hit@1     : was the right source the very first result?
  recall@5  : was it anywhere in the top 5?
  MRR       : mean of 1/rank (1.0 = always first, 0.5 = usually second...)
for dense-only, sparse-only (BM25) and hybrid search, side by side.
"""

from __future__ import annotations

import json
from pathlib import Path

from .config import Settings
from .embed import make_embedder
from .store import VectorStore


def evaluate(s: Settings | None = None, golden: Path | None = None, k: int = 5) -> dict[str, dict[str, float]]:
    s = s or Settings()
    golden = golden or s.raw_dir / "golden.jsonl"
    cases = [json.loads(line) for line in golden.read_text().splitlines() if line.strip()]
    embedder = make_embedder(s)
    store = VectorStore(s, embedder.dim)
    results: dict[str, dict[str, float]] = {}
    misses: dict[str, list[str]] = {}
    ranks: dict[str, dict[str, int | None]] = {c["question"]: {} for c in cases}
    try:
        for mode in ("sparse", "dense", "hybrid"):
            hit1 = rec = mrr = 0.0
            for case in cases:
                points = store.search(embedder.embed_query(case["question"]), k=k, mode=mode)
                sources = list(dict.fromkeys(p.payload["source_id"] for p in points))  # de-dup chunks per source
                rank = sources.index(case["expect"]) + 1 if case["expect"] in sources else None
                ranks[case["question"]][mode] = rank
                if rank:
                    hit1 += rank == 1
                    rec += 1
                    mrr += 1 / rank
                else:
                    misses.setdefault(mode, []).append(case["question"])
            n = len(cases)
            results[mode] = {"hit@1": round(hit1 / n, 3), f"recall@{k}": round(rec / n, 3), "mrr": round(mrr / n, 3)}
    finally:
        store.close()
    results["_misses"] = misses  # type: ignore[assignment]
    results["_ranks"] = ranks  # type: ignore[assignment]
    return results
