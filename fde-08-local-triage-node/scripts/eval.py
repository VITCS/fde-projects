"""Quality on 168 labeled tickets: rules only vs model only vs rules + model, per model size.

    uv run python scripts/eval.py                 # qwen3:8b and qwen3:4b via Ollama
    MODELS=qwen3:8b uv run python scripts/eval.py

The number that matters most is LEAKS: tickets where a protected string (a name, a card,
a diagnosis...) would have left the building. Next: restricted tickets that escaped to the
cloud at all, and over-retention (tickets kept local that could have gone out).
"""

from __future__ import annotations

import asyncio
import json
import os
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from triage_node.llm import OllamaBackend  # noqa: E402
from triage_node.models import Route, Ticket  # noqa: E402
from triage_node.samples import build, leaked  # noqa: E402
from triage_node.triage import TriageNode  # noqa: E402

GT_ROUTE = {"public": Route.cloud, "confidential": Route.cloud_redacted, "restricted": Route.local_only}
URG = ["low", "normal", "high", "critical"]
OUT = Path(__file__).resolve().parents[1] / "data" / "eval.json"


class Cached:
    """Call the model once per ticket and reuse the answer for the model-only and combined runs."""

    def __init__(self, inner):
        self.inner, self.cache, self.name = inner, {}, inner.name

    async def complete(self, text):
        if text not in self.cache:
            self.cache[text] = await self.inner.complete(text)
        return self.cache[text]


def score(samples, results) -> dict:
    leaks, leak_strings, escapes, over, route_ok, cat_ok, urg_ok, urg_near = [], 0, 0, 0, 0, 0, 0, 0
    wrong_routes = []
    for s, r in zip(samples, results):
        out = r.redacted_text if r.route != Route.local_only else ""
        hit = leaked(s.protect, out or "")
        if hit:
            leaks.append({"id": s.id, "leaked": hit, "route": r.route.value, "text": s.text})
            leak_strings += len(hit)
        escapes += s.sensitivity == "restricted" and r.route != Route.local_only
        over += s.sensitivity != "restricted" and r.route == Route.local_only
        route_ok += r.route == GT_ROUTE[s.sensitivity]
        if r.route != GT_ROUTE[s.sensitivity]:
            wrong_routes.append({"id": s.id, "expected": GT_ROUTE[s.sensitivity].value, "got": r.route.value, "reasons": r.reasons, "text": s.text})
        cat_ok += r.category.value == s.category
        urg_ok += r.urgency.value == s.urgency
        urg_near += abs(URG.index(r.urgency.value) - URG.index(s.urgency)) <= 1
    n = len(samples)
    pii_tickets = sum(1 for s in samples if s.protect)
    ms = sorted(r.model_ms for r in results if r.model_ms)
    return {
        "tickets": n, "leak_tickets": len(leaks), "leak_rate_of_pii_tickets": round(len(leaks) / pii_tickets, 4),
        "leaked_strings": leak_strings, "restricted_escapes": escapes, "over_retention": over,
        "route_accuracy": round(route_ok / n, 4), "category_accuracy": round(cat_ok / n, 4),
        "urgency_exact": round(urg_ok / n, 4), "urgency_within_one": round(urg_near / n, 4),
        "degraded": sum(r.degraded for r in results),
        "model_ms_p50": round(ms[len(ms) // 2]) if ms else 0, "model_ms_p95": round(ms[int(len(ms) * 0.95)]) if ms else 0,
        "examples_of_leaks": leaks[:6],
        "wrong_routes": wrong_routes,
    }


async def main() -> None:
    samples = build()
    models = os.environ.get("MODELS", "qwen3:8b,qwen3:4b").split(",")
    report = {"n": len(samples), "configs": {}}
    rules = TriageNode(OllamaBackend(), use_model=False)
    report["configs"]["rules only"] = score(samples, [await rules.triage(Ticket(id=s.id, text=s.text)) for s in samples])
    for m in models:
        backend = Cached(OllamaBackend(model=m, timeout_s=60))
        await backend.inner.complete("warm up")          # load weights before timing anything
        t = time.perf_counter()
        both = []
        for i, s in enumerate(samples):
            both.append(await TriageNode(backend).triage(Ticket(id=s.id, text=s.text)))
            if i % 24 == 23:
                print(f"  {m}: {i + 1}/{len(samples)}", flush=True)
        wall = time.perf_counter() - t
        alone = [await TriageNode(backend, use_rules=False).triage(Ticket(id=s.id, text=s.text)) for s in samples]
        for r_alone, r_both in zip(alone, both):
            r_alone.model_ms = r_both.model_ms                # same call, timed once
        report["configs"][f"{m} only"] = score(samples, alone)
        report["configs"][f"rules + {m}"] = score(samples, both)
        report["configs"][f"rules + {m}"]["tickets_per_s_sequential"] = round(len(samples) / wall, 2)
        toks = [st for _, st in backend.cache.values() if st.get("output_tokens")]
        report["configs"][f"rules + {m}"]["tokens"] = {
            "prompt_mean": round(statistics.fmean(x["prompt_tokens"] for x in toks)),
            "output_mean": round(statistics.fmean(x["output_tokens"] for x in toks)),
            "prefill_ms_mean": round(statistics.fmean(x["prefill_ms"] for x in toks)),
            "decode_ms_mean": round(statistics.fmean(x["decode_ms"] for x in toks)),
            "decode_tok_s": round(sum(x["output_tokens"] for x in toks) / (sum(x["decode_ms"] for x in toks) / 1000), 1),
        }
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(report, indent=2))
    cols = ["leak_tickets", "restricted_escapes", "over_retention", "route_accuracy", "category_accuracy", "urgency_exact", "urgency_within_one", "model_ms_p50", "model_ms_p95"]
    print(f"\n{'config':<22}" + "".join(f"{c[:14]:>15}" for c in cols))
    for name, c in report["configs"].items():
        print(f"{name:<22}" + "".join(f"{c[k]:>15}" for k in cols))
    print(f"\nwritten to {OUT}")


if __name__ == "__main__":
    asyncio.run(main())
