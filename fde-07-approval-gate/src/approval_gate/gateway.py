"""The HTTP front door. Two callers, two trust models:

  AI agent  → POST /agent/purchase-requests     (bearer token; starts a workflow)
            → GET  /agent/purchase-requests/id  (status, even while workers are down)
  Slack     → POST /slack/interactions          (HMAC signature; sends a SIGNAL)

The gateway never decides anything. It authenticates, translates, and hands off to
Temporal. A click turns into a durable signal in milliseconds, which matters twice:
Slack wants an answer within 3 seconds, and the signal is stored even if every worker
is down at that moment.
"""

from __future__ import annotations

import json
import urllib.parse
from datetime import timedelta

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.common import WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.service import RPCError

from .config import Settings
from .models import Decision, LineItem, PurchaseRequest
from .policy import money
from .slack import verify
from .workflow import PurchaseApprovalWorkflow


class ItemIn(BaseModel):
    sku: str = Field(min_length=1, max_length=64)
    description: str = Field(min_length=1, max_length=200)
    quantity: int = Field(gt=0, le=1_000_000)
    unit_price_cents: int = Field(gt=0, le=10_000_000_000)


class PurchaseIn(BaseModel):
    request_id: str = Field(pattern=r"^[A-Za-z0-9._-]{6,64}$")   # the agent's idempotency key
    on_behalf_of: str = Field(pattern=r"^U[A-Z0-9]{2,20}$")
    vendor: str = Field(min_length=1, max_length=200)
    currency: str = Field(default="USD", pattern=r"^[A-Z]{3}$")
    items: list[ItemIn] = Field(min_length=1, max_length=50)
    justification: str = Field(min_length=10, max_length=2000)


def create_gateway(s: Settings, client: Client) -> FastAPI:
    app = FastAPI(title="approval-gate")

    def agent_from(authorization: str | None) -> str:
        token = (authorization or "").removeprefix("Bearer ").strip()
        agent = s.agent_tokens.get(token)
        if not agent:
            raise HTTPException(401, "unknown agent token")
        return agent

    @app.post("/agent/purchase-requests", status_code=202)
    async def submit(body: PurchaseIn, authorization: str | None = Header(None)):
        agent = agent_from(authorization)
        req = PurchaseRequest(request_id=body.request_id, requested_by_agent=agent,   # from the token, never the body
                              on_behalf_of=body.on_behalf_of, vendor=body.vendor, currency=body.currency,
                              items=[LineItem(**i.model_dump()) for i in body.items], justification=body.justification)
        try:
            await client.start_workflow(
                PurchaseApprovalWorkflow.run, req, id=req.request_id, task_queue=s.task_queue,
                # One workflow per request id, forever: an agent retrying a timed-out call can't buy twice.
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
                memo={"agent": agent, "digest": req.digest(), "amount_cents": req.amount_cents},
            )
        except WorkflowAlreadyStartedError:
            memo = await (await client.get_workflow_handle(req.request_id).describe()).memo()
            if memo.get("digest") != req.digest() or memo.get("agent") != agent:
                return JSONResponse({"error": "request_id already used for a different request"}, status_code=409)
            return JSONResponse({"request_id": req.request_id, "duplicate": True, "digest": req.digest()}, status_code=200)
        return {"request_id": req.request_id, "status": "submitted", "amount": money(req.amount_cents, req.currency), "digest": req.digest()}

    @app.get("/agent/purchase-requests/{request_id}")
    async def status(request_id: str, authorization: str | None = Header(None)):
        agent = agent_from(authorization)
        h = client.get_workflow_handle_for(PurchaseApprovalWorkflow.run, request_id)   # typed: result() → Outcome
        try:
            desc = await h.describe()
        except RPCError:
            raise HTTPException(404, "no such request")
        if (await desc.memo()).get("agent") != agent:
            raise HTTPException(404, "no such request")       # don't reveal other agents' requests
        if desc.status == WorkflowExecutionStatus.COMPLETED:
            out = await h.result()
            return {"request_id": request_id, "done": True, "status": out.status, "purchase_order": out.purchase_order,
                    "approvals": [{"by": r.name, "at": r.at} for r in out.approvals]}
        if desc.status != WorkflowExecutionStatus.RUNNING:
            return {"request_id": request_id, "done": True, "status": desc.status.name.lower()}
        try:
            # A query is answered by a worker from workflow memory. No worker → no answer, and that's OK.
            st = await h.query(PurchaseApprovalWorkflow.state, rpc_timeout=timedelta(seconds=3))
            return {"request_id": request_id, "done": False, **st}
        except RPCError:
            return {"request_id": request_id, "done": False, "status": "running",
                    "detail": "no worker is online right now; the request is safe and will continue when one returns"}

    @app.post("/slack/interactions")
    async def interactions(request: Request):
        raw = await request.body()   # the RAW bytes: the signature covers exactly these
        if not verify(s.slack_signing_secret, request.headers.get("x-slack-request-timestamp"),
                      request.headers.get("x-slack-signature"), raw):
            return JSONResponse({"error": "invalid signature"}, status_code=401)
        try:
            payload = json.loads(urllib.parse.parse_qs(raw.decode())["payload"][0])
            if payload.get("type") != "block_actions":
                return {"ok": True}
            action = payload["actions"][0]
            value = json.loads(action["value"])
            user_id, wf, digest = payload["user"]["id"], value["wf"], value["d"]
        except (KeyError, IndexError, ValueError, TypeError):
            return JSONResponse({"error": "malformed payload"}, status_code=400)

        try:
            await client.get_workflow_handle(wf).signal(
                PurchaseApprovalWorkflow.decide, Decision(slack_user_id=user_id, action=action["action_id"], request_digest=digest))
        except RPCError:
            return _ephemeral("This request is already closed. Nothing was changed.")

        # The workflow makes the real decision. This is just a friendly hint for the clicker.
        approvers = {a["slack_user_id"] for a in json.loads(s.directory_path.read_text())["approvers"]}
        if user_id not in approvers:
            return _ephemeral("You're not on the approver list. Your click was logged but does not count.")
        return _ephemeral(f"Got it: your {action['action_id']} is recorded. The message updates in a moment.")

    @app.get("/healthz")
    async def healthz():
        return {"ok": True}

    return app


def _ephemeral(text: str) -> dict:
    # In real Slack you'd also POST this to the payload's response_url to show it only to the clicker.
    return {"response_type": "ephemeral", "replace_original": False, "text": text}
