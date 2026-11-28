import asyncio
import copy
import uuid
from datetime import timedelta

import httpx
import pytest
from temporalio.testing import WorkflowEnvironment

from approval_gate.config import Settings
from approval_gate.gateway import create_gateway
from approval_gate.mock_procurement import create_procurement
from approval_gate.mock_slack import create_slack
from approval_gate.testing import SAMPLE_REQUEST, HostRouter
from approval_gate.worker import build_worker


@pytest.fixture(scope="session")
async def env():
    # Temporal's test server with TIME SKIPPING: a 48-hour timer fires in milliseconds
    # whenever the test is waiting on a workflow result and nothing else is running.
    e = await WorkflowEnvironment.start_time_skipping()
    yield e
    await e.shutdown()


class Rig:
    """One isolated world per test: its own task queue, mocks, worker and gateway."""

    def __init__(self, env):
        self.env = env
        self.s = Settings(slack_api_url="http://slack.mock/api", procurement_url="http://erp.mock",
                          task_queue=f"tq-{uuid.uuid4().hex[:8]}")
        self.slack, self.erp = create_slack(), create_procurement()
        self.router = HostRouter({"slack.mock": self.slack, "erp.mock": self.erp})
        self.gw = httpx.AsyncClient(transport=httpx.ASGITransport(app=create_gateway(self.s, env.client)), base_url="http://gw")
        self.auth = {"authorization": "Bearer dev-agent-token"}
        self.started: set[str] = set()

    def request(self, **over) -> dict:
        r = copy.deepcopy(SAMPLE_REQUEST)
        r["request_id"] = f"req-{uuid.uuid4().hex[:12]}"
        r.update(over)
        return r

    def worker(self, **options):
        return build_worker(self.env.client, self.s, self.router, **options)

    async def submit(self, body: dict) -> httpx.Response:
        self.started.add(body["request_id"])
        return await self.gw.post("/agent/purchase-requests", json=body, headers=self.auth)

    async def message(self, timeout: float = 10) -> dict:
        for _ in range(int(timeout / 0.05)):
            if self.slack.state.messages:
                return copy.deepcopy(next(iter(self.slack.state.messages.values())))
            await asyncio.sleep(0.05)
        raise TimeoutError("no approval message posted")

    async def state(self, rid: str) -> dict:
        return (await self.gw.get(f"/agent/purchase-requests/{rid}", headers=self.auth)).json()

    async def until(self, rid: str, pred, timeout: float = 10) -> dict:
        st = {}
        for _ in range(int(timeout / 0.05)):
            st = await self.state(rid)
            if pred(st):
                return st
            await asyncio.sleep(0.05)
        raise AssertionError(f"condition not met, last state: {st}")

    async def result(self, rid: str, step: timedelta = timedelta(hours=2)):
        """Wait for the outcome while pushing the test server's clock forward in steps.
        Timers (the 4 h reminder, the 48 h expiry, retry backoff) fire in milliseconds."""
        task = asyncio.ensure_future(self.handle(rid).result())
        while not task.done():
            await asyncio.wait({task}, timeout=0.1)
            if not task.done():
                await self.env.sleep(step)
        return task.result()

    def handle(self, rid: str):
        from approval_gate.workflow import PurchaseApprovalWorkflow
        return self.env.client.get_workflow_handle_for(PurchaseApprovalWorkflow.run, rid)


@pytest.fixture
async def rig(env):
    r = Rig(env)
    yield r
    await r.gw.aclose()
    # Leave no waiting workflows behind: their timers would hold up time skipping in later tests.
    for rid in r.started:
        try:
            await r.handle(rid).terminate("test finished")
        except Exception:
            pass
