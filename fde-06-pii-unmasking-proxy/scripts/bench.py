"""What does protection cost, and how good is detection? Run: make bench

  1. Detection quality on 5,000 labeled snippets (precision / recall, per category)
  2. Speed: detection throughput, and the proxy's added latency per request
  3. Streaming: restore correctness over 5,000 random chunkings, and the hold-back
  4. Token cost: how much longer a token is than the value it replaces
  5. Audit: append rate and the time to verify a 10,000-entry chain
"""

from __future__ import annotations

import asyncio
import os
import random
import statistics
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from pii_proxy.audit import AuditLog  # noqa: E402
from pii_proxy.config import Settings  # noqa: E402
from pii_proxy.detect import find_pii  # noqa: E402
from pii_proxy.masking import Context, StreamRestorer, mask_text, restore_text  # noqa: E402
from pii_proxy.mock_llm import create_mock  # noqa: E402
from pii_proxy.proxy import create_app  # noqa: E402
from pii_proxy.samples import corpus  # noqa: E402
from pii_proxy.vault import Vault  # noqa: E402

os.environ.setdefault("MASTER_KEY", "ZGV2LW9ubHktbWFzdGVyLWtleS0zMi1ieXRlcyEhISE=")

# ── 1. detection ──
data = corpus(5000)
tp = fp = fn = 0
fps, fns = Counter(), Counter()
for text, labels, cat in data:
    got = {(f.kind, f.normalized) for f in find_pii(text)}
    want = set(labels)
    tp, fp, fn = tp + len(got & want), fp + len(got - want), fn + len(want - got)
    if got - want:
        fps[cat] += 1
    if want - got:
        fns[cat] += 1
negatives = sum(1 for _, labels, _ in data if not labels)
print("1. Detection on 5,000 labeled snippets")
print(f"   true PII found {tp}, missed {fn}  →  recall {tp / (tp + fn):.3f}")
print(f"   false positives {fp} (in {negatives} hard-negative snippets)  →  precision {tp / (tp + fp):.3f}")
print(f"   false positives by category: {dict(fps) or 'none'}")

# ── 2. speed ──
blob = " ".join(t for t, _, _ in data)
t0 = time.perf_counter()
for _ in range(5):
    find_pii(blob)
mbps = 5 * len(blob.encode()) / (time.perf_counter() - t0) / 1e6
print(f"\n2. Speed\n   detection: {mbps:.1f} MB/s on mixed text ({len(blob) // 1000} KB corpus)")


async def proxy_overhead() -> tuple[float, float]:
    mock = create_mock()
    s = Settings()
    s.data_dir, s.upstream_openai = Path(tempfile.mkdtemp()), "http://mock/v1"
    app = create_app(s, transport=httpx.ASGITransport(app=mock))
    body = {"model": "m", "messages": [{"role": "system", "content": "You are a support assistant. " * 20},
                                       {"role": "user", "content": "Customer SSN 123-45-6789 disputes a charge on 4111 1111 1111 1111. " * 5}]}
    direct, proxied = [], []
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=mock), base_url="http://mock") as m, \
                   httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://proxy") as p:
            for _ in range(300):
                t = time.perf_counter(); await m.post("/v1/chat/completions", json=body); direct.append(time.perf_counter() - t)
                t = time.perf_counter(); await p.post("/v1/chat/completions", json=body, headers={"authorization": "Bearer dev-support-key"}); proxied.append(time.perf_counter() - t)
    return statistics.median(direct) * 1000, statistics.median(proxied) * 1000

d, p = asyncio.run(proxy_overhead())
print(f"   ~2 KB chat request, 10 PII values: direct {d:.2f} ms · through the proxy {p:.2f} ms · added {p - d:.2f} ms (incl. 2 audit writes)")

# ── 3. streaming ──
vault = Vault(":memory:", os.urandom(32))
policy = {"SSN": "full", "CARD": "full"}
src = mask_text("Refund [case 12] for SSN 123-45-6789 to card 4111 1111 1111 1111, not 5555 5555 5555 4444. See [policy](x).", Context(vault, "t", "s", policy))
expected = restore_text(src, Context(vault, "t", "s", policy))
rng = random.Random(1)
ok, hold = 0, 0
for _ in range(5000):
    r = StreamRestorer(Context(vault, "t", "s", policy))
    out, i = [], 0
    while i < len(src):
        n = rng.randint(1, 12)
        out.append(r.feed(src[i:i + n]))
        hold = max(hold, len(r.buf))
        i += n
    ok += ("".join(out) + r.flush()) == expected
print(f"\n3. Streaming restore: {ok}/5000 random chunkings identical to the non-streamed result; max held back {hold} chars")

# ── 4. token cost ──
for label, value in [("SSN", "123-45-6789"), ("Visa", "4111 1111 1111 1111"), ("Amex", "3782 822463 10005")]:
    tok = mask_text(value, Context(vault, "t", "s", policy))
    print(("\n4. Token length vs original\n" if label == "SSN" else "") + f"   {label:5} {len(value):2} chars → {len(tok)} chars  ({tok})")

# ── 5. audit ──
with tempfile.TemporaryDirectory() as tmp:
    log = AuditLog(Path(tmp) / "a.db", b"k" * 32)
    t0 = time.perf_counter()
    for i in range(10_000):
        log.append("acme", "agent", "unmask", f"r{i}", {"revealed": [{"token": "x", "kind": "SSN", "mode": "last4"}]})
    append_s = time.perf_counter() - t0
    t0 = time.perf_counter()
    v = log.verify()
    print(f"\n5. Audit: {10_000 / append_s:,.0f} appends/s · verifying 10,000 entries took {time.perf_counter() - t0:.2f} s (ok={v.ok})")
