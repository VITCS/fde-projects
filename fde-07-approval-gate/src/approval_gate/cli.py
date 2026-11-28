"""approval-gate <command>. `approval-gate -h` lists them."""

from __future__ import annotations

import argparse
import asyncio
import copy
import json
import shutil
import sys

import uvicorn


def _serve(app, port: int) -> None:
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


async def _gateway(port: int) -> None:
    from temporalio.client import Client

    from .config import Settings
    from .gateway import create_gateway

    s = Settings()
    client = await Client.connect(s.temporal_address, namespace=s.temporal_namespace)
    server = uvicorn.Server(uvicorn.Config(create_gateway(s, client), host="127.0.0.1", port=port, log_level="warning"))
    print(f"gateway on http://127.0.0.1:{port}", flush=True)
    await server.serve()


async def _demo() -> None:
    """The whole story in one process: an ephemeral Temporal dev server, mocks, worker, gateway."""
    import httpx
    from temporalio.testing import WorkflowEnvironment

    from .config import Settings
    from .gateway import create_gateway
    from .mock_procurement import create_procurement
    from .mock_slack import click, create_slack
    from .testing import SAMPLE_REQUEST, HostRouter, render
    from .worker import build_worker

    temporal = shutil.which("temporal")
    if not temporal:
        sys.exit("needs the Temporal CLI: brew install temporal (or see README)")
    s = Settings(slack_api_url="http://slack.mock/api", procurement_url="http://erp.mock", task_queue="demo")
    slack, erp = create_slack(), create_procurement()
    router = HostRouter({"slack.mock": slack, "erp.mock": erp})
    async with await WorkflowEnvironment.start_local(dev_server_existing_path=temporal) as env:
        gw_app = create_gateway(s, env.client)
        async with build_worker(env.client, s, router), \
                httpx.AsyncClient(transport=httpx.ASGITransport(app=gw_app), base_url="http://gw") as gw:
            auth = {"authorization": "Bearer dev-agent-token"}
            print("\n1. The procurement agent asks to buy 25 laptops (USD 50,000):")
            r = await gw.post("/agent/purchase-requests", json=SAMPLE_REQUEST, headers=auth)
            print(f"   {r.status_code} {r.json()}")
            r = await gw.post("/agent/purchase-requests", json=SAMPLE_REQUEST, headers=auth)
            print(f"   agent retries the same call → {r.status_code} duplicate={r.json().get('duplicate')} (no second workflow)")

            msg = await _first_message(slack)
            print("\n2. Slack, #purchase-approvals:\n" + render(msg))

            secret = s.slack_signing_secret
            steps = [("U0MGR0001", "Maya (manager, limit USD 10,000)"),
                     ("U0OPS0001", "Sam (director, but the request is on their behalf)"),
                     ("U0FIN0001", "Omar (finance)"),
                     ("U0DIR0001", "Grace (director)")]
            print("\n3. People click Approve:")
            for uid, who in steps:
                r = await click(gw, msg, "approve", uid, secret)
                await asyncio.sleep(0.6)
                st = (await gw.get(f"/agent/purchase-requests/{SAMPLE_REQUEST['request_id']}", headers=auth)).json()
                last = st.get("approvals") or st.get("decisions")
                verdict = (last[-1].get("reason") if isinstance(last, list) and last and "reason" in last[-1] else st["status"])
                print(f"   {who:<52} → {verdict}")

            out = None
            for _ in range(50):
                out = (await gw.get(f"/agent/purchase-requests/{SAMPLE_REQUEST['request_id']}", headers=auth)).json()
                if out.get("done"):
                    break
                await asyncio.sleep(0.2)
            print(f"\n4. What the agent sees: {json.dumps(out)}")
            print("\n5. Slack message now:\n" + render(slack.state.messages[msg['ts']]))
            print(f"\n6. Procurement system: {len(erp.state.orders)} order(s): {list(erp.state.orders.values())}")
            r = await click(gw, msg, "approve", "U0CFO0001", secret)
            print(f"\n7. A stale Slack tab still shows the buttons; a late click → {r.json()['text']}")


async def _first_message(slack, timeout: float = 15) -> dict:
    for _ in range(int(timeout / 0.1)):
        if slack.state.messages:
            # A copy: what a person's Slack app shows at this moment (it may go stale later).
            return copy.deepcopy(next(iter(slack.state.messages.values())))
        await asyncio.sleep(0.1)
    raise TimeoutError("no Slack message was posted")


def main() -> None:
    ap = argparse.ArgumentParser(prog="approval-gate", description="Durable human approval for agent actions (Temporal + Slack).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("worker", help="run a worker (needs Temporal: `temporal server start-dev`)")
    g = sub.add_parser("gateway", help="run the HTTP gateway (agent API + Slack interactions)")
    g.add_argument("--port", type=int, default=8090)
    m = sub.add_parser("mock-slack", help="run the fake Slack Web API")
    m.add_argument("--port", type=int, default=8091)
    e = sub.add_parser("mock-erp", help="run the fake procurement API")
    e.add_argument("--port", type=int, default=8092)
    sub.add_parser("demo", help="the full story in one process (starts its own Temporal dev server)")
    a = ap.parse_args()

    if a.cmd == "worker":
        from .config import Settings
        from .worker import run_worker
        asyncio.run(run_worker(Settings()))
    elif a.cmd == "gateway":
        asyncio.run(_gateway(a.port))
    elif a.cmd == "mock-slack":
        from .mock_slack import create_slack
        _serve(create_slack(), a.port)
    elif a.cmd == "mock-erp":
        from .mock_procurement import create_procurement
        _serve(create_procurement(), a.port)
    elif a.cmd == "demo":
        asyncio.run(_demo())


if __name__ == "__main__":
    main()
