"""Real crashes, real processes. No mocks of Temporal, no in-process tricks.

Starts the Temporal dev server with its state in a SQLite FILE, the two mock services,
the gateway and a worker, each as its own OS process. Then:

  Scenario A: crash everything while waiting for a human
     1. agent submits a $50k PO; Omar (finance) approves → "waiting for 1 more"
     2. kill -9 the worker
     3. Grace (director) clicks Approve while NO worker exists  → accepted
     4. kill -9 the Temporal server itself; start it again from the same file
     5. start a fresh worker → it replays history, sees both approvals, creates the PO

  Scenario B: crash in the middle of creating the PO
     1. the procurement API commits the order, then stalls before answering
     2. kill -9 the worker during that stall (the PO exists; nobody knows its number)
     3. start a fresh worker → after the activity timeout, Temporal retries with the
        same idempotency key → the API returns the SAME PO. One order, not two.

    uv run python scripts/crash_test.py
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from approval_gate.mock_slack import click  # noqa: E402
from approval_gate.testing import SAMPLE_REQUEST  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "crash"
PORTS = {"temporal": 7244, "slack": 8191, "erp": 8192, "gateway": 8190}
ENV = {**os.environ,
       "TEMPORAL_ADDRESS": f"127.0.0.1:{PORTS['temporal']}", "TASK_QUEUE": "crash-test",
       "SLACK_API_URL": f"http://127.0.0.1:{PORTS['slack']}/api", "PROCUREMENT_URL": f"http://127.0.0.1:{PORTS['erp']}",
       "PYTHONUNBUFFERED": "1"}
SECRET = "dev-signing-secret"
AUTH = {"authorization": "Bearer dev-agent-token"}
T0 = time.monotonic()
procs: dict[str, subprocess.Popen] = {}


def log(msg: str) -> None:
    print(f"[{time.monotonic() - T0:6.2f}s] {msg}", flush=True)


def start(name: str, *cmd: str) -> None:
    out = open(DATA / f"{name}.log", "ab")
    procs[name] = subprocess.Popen(cmd, cwd=ROOT, env=ENV, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)


def kill9(name: str) -> None:
    p = procs.pop(name)
    os.killpg(p.pid, signal.SIGKILL)       # no cleanup, no goodbye: like pulling the power cord
    p.wait()


def wait_port(port: int, timeout: float = 30) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.1)
    raise TimeoutError(f"port {port} never opened")


def start_temporal() -> None:
    start("temporal", "temporal", "server", "start-dev", "--headless", "--log-level", "error",
          "--db-filename", str(DATA / "temporal.db"), "--port", str(PORTS["temporal"]))
    wait_port(PORTS["temporal"])


async def until(fn, what: str, timeout: float = 60, every: float = 0.1):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            v = await fn()
            if v:
                return v
        except httpx.HTTPError:
            pass
        await asyncio.sleep(every)
    raise TimeoutError(what)


async def main() -> None:
    shutil.rmtree(DATA, ignore_errors=True)
    DATA.mkdir(parents=True)
    results: dict = {}
    approval_gate = str(ROOT / ".venv" / "bin" / "approval-gate")
    start_temporal()
    start("slack", approval_gate, "mock-slack", "--port", str(PORTS["slack"]))
    start("erp", approval_gate, "mock-erp", "--port", str(PORTS["erp"]))
    start("gateway", approval_gate, "gateway", "--port", str(PORTS["gateway"]))
    start("worker", approval_gate, "worker")
    for k in ("slack", "erp", "gateway"):
        wait_port(PORTS[k])
    log("temporal (sqlite file), mock slack, mock erp, gateway, worker: all up")

    gw = httpx.AsyncClient(base_url=f"http://127.0.0.1:{PORTS['gateway']}", timeout=10)
    sl = httpx.AsyncClient(base_url=f"http://127.0.0.1:{PORTS['slack']}", timeout=10)
    erp = httpx.AsyncClient(base_url=f"http://127.0.0.1:{PORTS['erp']}", timeout=10)

    async def messages():
        return (await sl.get("/api/_messages")).json()

    async def status(rid):
        return (await gw.get(f"/agent/purchase-requests/{rid}", headers=AUTH)).json()

    try:
        # ───────────── Scenario A ─────────────
        rid = "crash-a-0001"
        r = await gw.post("/agent/purchase-requests", json=dict(SAMPLE_REQUEST, request_id=rid), headers=AUTH)
        log(f"A1 agent submitted {rid}: {r.status_code}")
        msg = (await until(messages, "approval message"))[0]
        await click(gw, msg, "approve", "U0FIN0001", SECRET)
        await until(lambda: _has(messages, "waiting for 1 more"), "partial approval shown")
        log("A1 Omar approved → Slack shows 'waiting for 1 more (a director or CFO)'")

        kill9("worker")
        log("A2 kill -9 worker            (no worker exists now)")
        t = time.monotonic()
        r = await click(gw, msg, "approve", "U0DIR0001", SECRET)
        results["signal_without_worker_ms"] = round((time.monotonic() - t) * 1000, 1)
        log(f"A3 Grace clicks Approve → HTTP {r.status_code} in {results['signal_without_worker_ms']} ms: {r.json()['text']}")
        st = await status(rid)
        log(f"A3 agent polls status → {st['status']}: {st.get('detail', '')}")

        kill9("temporal")
        log("A4 kill -9 temporal server   (the database file is all that's left)")
        start_temporal()
        log("A4 temporal restarted from the same file")
        t = time.monotonic()
        start("worker", approval_gate, "worker")
        log("A5 fresh worker started")
        st = await until(lambda: _done(status, rid), "scenario A to finish", timeout=90, every=0.2)
        results["recovery_after_restart_s"] = round(time.monotonic() - t, 2)
        stats = (await erp.get("/_stats")).json()
        log(f"A5 done in {results['recovery_after_restart_s']} s → {st['status']}, {st['purchase_order']}, approvals {[a['by'] for a in st['approvals']]}")
        log(f"A5 procurement: {stats['orders']} order(s)")
        assert st["status"] == "approved" and stats["orders"] == 1
        results["scenario_a"] = {"status": st["status"], "po": st["purchase_order"], "orders": stats["orders"]}

        # ───────────── Scenario B ─────────────
        rid = "crash-b-0001"
        await erp.post("/_faults", json={"delay_after_commit_s": 60})
        await gw.post("/agent/purchase-requests", json=dict(SAMPLE_REQUEST, request_id=rid), headers=AUTH)
        msg = (await until(lambda: _for(messages, rid), "approval message B"))
        await click(gw, msg, "approve", "U0FIN0001", SECRET)
        await click(gw, msg, "approve", "U0CFO0001", SECRET)
        log(f"B1 {rid}: Omar + Lena (CFO) approved; procurement will commit, then stall")
        await until(lambda: _orders_at_least(erp, 2), "order B committed")
        kill9("worker")
        log("B2 order committed in procurement; kill -9 worker before it learns the PO number")
        t = time.monotonic()
        start("worker", approval_gate, "worker")
        log("B3 fresh worker started; Temporal will retry after the 30 s activity timeout")
        st = await until(lambda: _done(status, rid), "scenario B to finish", timeout=120, every=0.5)
        results["recovery_mid_activity_s"] = round(time.monotonic() - t, 2)
        stats = (await erp.get("/_stats")).json()
        orders = (await erp.get("/purchase-orders")).json()
        b_orders = [o for o in orders if o["amount_cents"] == 5_000_000]
        log(f"B3 done in {results['recovery_mid_activity_s']} s → {st['status']}, {st['purchase_order']}")
        log(f"B3 procurement: {stats['calls']} calls in total, {stats['orders']} orders (one per request)")
        assert st["status"] == "approved" and stats["orders"] == 2 and len({o['po_number'] for o in b_orders}) == 2
        results["scenario_b"] = {"status": st["status"], "po": st["purchase_order"], "calls": stats["calls"], "orders": stats["orders"]}
        (DATA / "results.json").write_text(json.dumps(results, indent=2))
        log(f"PASS  {json.dumps(results)}")
    finally:
        for name in list(procs):
            kill9(name)


async def _has(messages, text):
    return any(text in json.dumps(m) for m in await messages())


async def _for(messages, rid):
    return next((m for m in await messages() if rid in json.dumps(m) and any(b["type"] == "actions" for b in m["blocks"])), None)


async def _done(status, rid):
    st = await status(rid)
    return st if st.get("done") else None


async def _orders_at_least(erp, n):
    return (await erp.get("/_stats")).json()["orders"] >= n


if __name__ == "__main__":
    asyncio.run(main())
