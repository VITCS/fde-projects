"""Speed: what "zero-latency" really costs on the hardware you have.

  1. cold start: loading the weights (why the model must stay resident)
  2. prompt caching: the long system prompt is computed once, then reused
  3. concurrency: tickets per second with 1, 2, 4, 8 in flight
  4. the rules layer alone

    uv run python scripts/bench.py          # MODEL=qwen3:8b by default
"""

from __future__ import annotations

import asyncio
import json
import os
import statistics
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from triage_node.detect import screen  # noqa: E402
from triage_node.llm import OllamaBackend  # noqa: E402
from triage_node.models import Ticket  # noqa: E402
from triage_node.samples import build  # noqa: E402
from triage_node.triage import TriageNode  # noqa: E402

MODEL = os.environ.get("MODEL", "qwen3:8b")
URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
OUT = Path(__file__).resolve().parents[1] / "data" / os.environ.get("BENCH_OUT", "bench.json")


def pct(xs, q):
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(q * len(xs)))])


async def main() -> None:
    samples = build()
    b = OllamaBackend(model=MODEL, url=URL, timeout_s=120)
    report: dict = {"model": MODEL}

    # 1. cold start
    async with httpx.AsyncClient(timeout=60) as http:
        await http.post(f"{URL}/api/generate", json={"model": MODEL, "keep_alive": 0})   # unload
    await asyncio.sleep(2)
    t = time.perf_counter()
    _, st = await b.complete(samples[7].text)
    report["cold"] = {"total_ms": round((time.perf_counter() - t) * 1000), "load_ms": round(st["load_ms"])}
    print(f"1. cold start: {report['cold']['total_ms']} ms for the first ticket, of which loading weights {report['cold']['load_ms']} ms")

    # 2. prompt cache: same system prompt, different tickets
    rows = []
    for s in samples[8:14]:
        _, st = await b.complete(s.text)
        rows.append(st)
    report["warm"] = {"prompt_tokens_evaluated": [r["prompt_tokens"] for r in rows],
                      "prefill_ms": [round(r["prefill_ms"]) for r in rows], "decode_ms": [round(r["decode_ms"]) for r in rows],
                      "output_tokens": [r["output_tokens"] for r in rows]}
    print(f"2. warm: prompt tokens evaluated per ticket {report['warm']['prompt_tokens_evaluated']}")
    print(f"   prefill ms {report['warm']['prefill_ms']} · decode ms {report['warm']['decode_ms']} · output tokens {report['warm']['output_tokens']}")

    # 3. concurrency
    node = TriageNode(b)
    report["concurrency"] = {}
    batch = samples[:32]
    for c in (1, 2, 4, 8):
        sem = asyncio.Semaphore(c)
        lat = []

        async def one(s):
            async with sem:
                r = await node.triage(Ticket(id=s.id, text=s.text))
                lat.append(r.latency_ms)

        t = time.perf_counter()
        await asyncio.gather(*(one(s) for s in batch))
        wall = time.perf_counter() - t
        report["concurrency"][c] = {"tickets_per_s": round(len(batch) / wall, 2), "p50_ms": pct(lat, .5), "p95_ms": pct(lat, .95)}
        print(f"3. {c} in flight: {report['concurrency'][c]['tickets_per_s']} tickets/s · p50 {report['concurrency'][c]['p50_ms']} ms · p95 {report['concurrency'][c]['p95_ms']} ms")

    # 4. rules alone
    texts = [s.text for s in samples]
    t = time.perf_counter()
    for _ in range(20):
        for x in texts:
            screen(x)
    us = (time.perf_counter() - t) / (20 * len(texts)) * 1e6
    report["rules_us_per_ticket"] = round(us, 1)
    print(f"4. rules layer alone: {us:.0f} µs per ticket")

    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(report, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
