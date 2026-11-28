"""triage-node <command>. `triage-node -h` lists them."""

from __future__ import annotations

import argparse
import asyncio
import json

import uvicorn


def _print_result(r) -> None:
    print(f"  {r.category.value:<15} {r.urgency.value:<9} {r.sensitivity.value:<13} → {r.route.value}"
          f"   ({r.latency_ms:.0f} ms, model {r.model_ms:.0f} ms)")
    for sp in r.spans:
        print(f"    · {sp.kind:<10} {sp.text!r:<44} [{sp.source}]")
    for why in r.reasons:
        print(f"    ↳ {why}")
    if r.redacted_text is not None:
        print(f"    leaves as: {r.redacted_text}")
    else:
        print("    leaves as: (nothing: stays on this machine)")


async def _triage(text: str) -> None:
    from .config import Settings
    from .models import Ticket
    from .server import make_backend
    from .triage import TriageNode

    s = Settings()
    r = await TriageNode(make_backend(s, None)).triage(Ticket(id="cli", text=text))
    _print_result(r)


async def _demo() -> None:
    """Five tickets through the real local model, plus a cloud draft for one."""
    import httpx

    from .config import Settings
    from .mock_cloud import create_cloud
    from .server import create_app

    s = Settings()
    cloud = create_cloud()
    app = create_app(s, cloud_transport=httpx.ASGITransport(app=cloud))
    tickets = [
        ("D1", "Your API has returned 503 for every request since 09:40 UTC. Checkout is down for all our customers.", False),
        ("D2", "Hi, this is Maria Lopez. I was charged twice on card 4111 1111 1111 1111. Please refund one. My phone is (415) 555-0132.", True),
        ("D3", "My claim for chemotherapy was denied. Patient: Wei Zhang, MRN 00482913. Surgery is next Tuesday, please review.", True),
        ("D4", "Can't log in. My username is priya.raman@proton.me and my password is blue-otter-77. Just fix it please.", True),
        ("D5", "Invoice INV-2025-118204 lists order 4471-2290-1183-5521 twice. Please send a corrected invoice.", False),
    ]
    print(f"model: {s.backend}:{s.model} at {s.model_url} · GPU slots {s.gpu_slots}\n")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://node") as node:
        for tid, text, draft in tickets:
            print(f"{tid}  {text}")
            r = (await node.post("/v1/triage", json={"id": tid, "text": text, "draft_reply": draft},
                                 headers={"authorization": f"Bearer {s.node_token}"})).json()
            from .models import TriageResult
            _print_result(TriageResult.model_validate(r["result"]))
            if r["reply"]:
                print(f"    cloud draft (restored locally): {r['reply']}")
            if r["queued_locally"]:
                print("    → queued for the on-prem team")
            print()
        print("What the cloud actually received:")
        for b in cloud.state.received:
            print("   ", b["messages"][-1]["content"].split("\n\n", 1)[1])
        print("\nmetrics:", json.dumps((await node.get("/metrics")).json()))


def main() -> None:
    ap = argparse.ArgumentParser(prog="triage-node", description="Local quantized triage + PII screen before cloud routing.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sv = sub.add_parser("serve", help="run the node API (default :8097)")
    sv.add_argument("--port", type=int, default=8097)
    mc = sub.add_parser("mock-cloud", help="run the fake cloud model (default :8098)")
    mc.add_argument("--port", type=int, default=8098)
    t = sub.add_parser("triage", help="triage one message with the local model")
    t.add_argument("text")
    sub.add_parser("demo", help="five tickets through the real local model")
    a = ap.parse_args()

    if a.cmd == "serve":
        from .config import Settings
        from .server import create_app
        uvicorn.run(create_app(Settings()), host="127.0.0.1", port=a.port, log_level="warning")
    elif a.cmd == "mock-cloud":
        from .mock_cloud import create_cloud
        uvicorn.run(create_cloud(), host="127.0.0.1", port=a.port, log_level="warning")
    elif a.cmd == "triage":
        asyncio.run(_triage(a.text))
    elif a.cmd == "demo":
        asyncio.run(_demo())


if __name__ == "__main__":
    main()
