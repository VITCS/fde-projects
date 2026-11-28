"""Command line: `pii-proxy <command>`. Run `pii-proxy -h` for the list."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path


def cmd_serve(a) -> None:
    import uvicorn

    from .proxy import create_app
    uvicorn.run(create_app(), host=a.host, port=a.port)


def cmd_mock(a) -> None:
    import uvicorn

    from .mock_llm import create_mock
    uvicorn.run(create_mock(), host="127.0.0.1", port=a.port)


def cmd_scan(a) -> None:
    from .detect import find_pii
    from .masking import Context, mask_text
    from .vault import Vault
    for f in find_pii(a.text):
        print(f"  {f.kind:4} {f.brand:10} {f.value!r} at {f.start}-{f.end}")
    ctx = Context(Vault(":memory:", os.urandom(32)), "demo", "demo", {})
    print("\nThe model would see:\n  " + mask_text(a.text, ctx))


def cmd_demo(a) -> None:
    import httpx

    from .config import Settings
    from .mock_llm import create_mock
    from .proxy import create_app

    async def run() -> None:
        mock = create_mock()
        s = Settings()
        s.data_dir, s.upstream_openai, s.upstream_anthropic = Path(tempfile.mkdtemp()), "http://mock/v1", "http://mock"
        app = create_app(s, transport=httpx.ASGITransport(app=mock))
        msg = "Customer SSN 123-45-6789 paid twice with 4111 1111 1111 1111 (once written 4111-1111-1111-1111)."
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://proxy") as c:
                print(f"User wrote:\n  {msg}\n")
                for role in ("support", "backoffice", "analytics"):
                    r = await c.post("/v1/chat/completions", headers={"authorization": f"Bearer dev-{role}-key"},
                                     json={"model": "m", "messages": [{"role": "user", "content": msg}]})
                    if role == "support":
                        print(f"The model received:\n  {mock.state.received[-1]['messages'][0]['content']}\n")
                    print(f"{role:10} sees: {r.json()['choices'][0]['message']['content'].split('You wrote: ')[1]}")
                r = await c.post("/v1/chat/completions", headers={"authorization": "Bearer dev-support-key"},
                                 json={"model": "m", "messages": [{"role": "user", "content": "INVENT an example"}]})
                print(f"\nModel invents an SSN → support sees: {r.json()['choices'][0]['message']['content']}")
                v = app.state.audit.verify()
                print(f"\nAudit log: {v.entries} entries, chain {'intact' if v.ok else 'BROKEN'}; latest entry:")
                print("  " + json.dumps(app.state.audit.entries(1)[0])[:300])
    asyncio.run(run())


def cmd_verify(a) -> None:
    from .audit import AuditLog
    from .config import Settings
    s = Settings()
    log = AuditLog(s.audit_path, s.audit_key, s.anchor_path)
    r = log.verify()
    ok, msg = log.check_anchors()
    print(f"{r.entries} entries · chain {'OK' if r.ok else f'BROKEN at seq {r.first_bad_seq}: {r.reason}'} · anchors: {msg}")
    sys.exit(0 if r.ok and ok else 1)


def cmd_audit(a) -> None:
    from .audit import AuditLog
    from .config import Settings
    s = Settings()
    for e in reversed(AuditLog(s.audit_path, s.audit_key).entries(a.limit)):
        print(f"#{e['seq']:<5} {e['tenant']:8} {e['actor']:16} {e['action']:12} {json.dumps(e['detail'])[:90]}")


def cmd_shred(a) -> None:
    from .audit import AuditLog
    from .config import Settings
    from .vault import Vault
    s = Settings()
    n = Vault(s.vault_path, s.master_key).shred(a.tenant)
    AuditLog(s.audit_path, s.audit_key, s.anchor_path).append(a.tenant, "admin-cli", "shred", "-", {"tokens_destroyed": n})
    print(f"Destroyed the data key for {a.tenant}: {n} tokens are now unrecoverable.")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="pii-proxy", description="Deterministic PII unmasking proxy")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="run the proxy")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8086)
    s.set_defaults(fn=cmd_serve)
    m = sub.add_parser("mock", help="run the mock LLM (OpenAI + Anthropic formats)")
    m.add_argument("--port", type=int, default=8087)
    m.set_defaults(fn=cmd_mock)
    sc = sub.add_parser("scan", help="show what would be detected and masked in a text")
    sc.add_argument("text")
    sc.set_defaults(fn=cmd_scan)
    sub.add_parser("demo", help="masking, three roles, invented PII and the audit log, in-process").set_defaults(fn=cmd_demo)
    sub.add_parser("verify-audit", help="verify the audit chain and anchors").set_defaults(fn=cmd_verify)
    au = sub.add_parser("audit", help="show recent audit entries")
    au.add_argument("--limit", type=int, default=20)
    au.set_defaults(fn=cmd_audit)
    sh = sub.add_parser("shred", help="crypto-shred a tenant (right to erasure)")
    sh.add_argument("tenant")
    sh.set_defaults(fn=cmd_shred)
    a = p.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
