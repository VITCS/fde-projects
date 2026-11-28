"""Activities: everything that touches the outside world (Slack, the procurement system,
the directory). Temporal retries them with backoff when they fail, and records their
results in the workflow history, so on replay they are NOT run again.

That last point is why the PO is created with an idempotency key: an activity can still
run twice in rare cases (the worker crashes after the procurement system answered but
before Temporal recorded the result). The key makes the second run return the same PO.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

import httpx
from temporalio import activity
from temporalio.exceptions import ApplicationError

from .models import Approver, PolicySnapshot, PurchaseRequest
from .policy import money
from .slack import SlackClient, approval_blocks, final_blocks


class Activities:
    def __init__(self, slack: SlackClient, procurement_url: str, directory_path: Path,
                 transport: httpx.AsyncBaseTransport | None = None):
        self.slack = slack
        self.transport = transport
        self.procurement_url = procurement_url.rstrip("/")
        self.directory_path = directory_path

    @activity.defn
    async def load_policy(self) -> PolicySnapshot:
        d = json.loads(self.directory_path.read_text())
        return PolicySnapshot(
            version=d["version"],
            approvers=[Approver(**a) for a in d["approvers"]],
            auto_approve_below_cents=d["auto_approve_below_cents"],
            two_approvals_from_cents=d["two_approvals_from_cents"],
            remind_after_s=d["remind_after_s"],
            escalate_to=d["escalate_to"],
            expire_after_s=d["expire_after_s"],
        )

    @activity.defn
    async def post_approval_request(self, req: PurchaseRequest, workflow_id: str, rule_summary: str) -> dict:
        r = await self.slack.post(f"Approval needed: {money(req.amount_cents, req.currency)} to {req.vendor}",
                                  approval_blocks(req, workflow_id, rule_summary))
        return {"channel": r["channel"], "ts": r["ts"]}

    @activity.defn
    async def post_reminder(self, req: PurchaseRequest, thread_ts: str, mentions: list[str], waited_s: int) -> None:
        who = " ".join(f"<@{u}>" for u in mentions)
        await self.slack.post(f"Reminder: still waiting ({waited_s // 3600} h) for {money(req.amount_cents, req.currency)} to {req.vendor}. Escalating to {who}.",
                              [{"type": "section", "text": {"type": "mrkdwn", "text": f":hourglass: Still waiting after {waited_s // 3600} h. Escalating to {who}."}}],
                              thread_ts=thread_ts)

    @activity.defn
    async def update_approval_message(self, req: PurchaseRequest, channel: str, ts: str, workflow_id: str, rule_summary: str, note: str) -> None:
        await self.slack.update(channel, ts, f"Approval needed: {money(req.amount_cents, req.currency)}", approval_blocks(req, workflow_id, rule_summary, note))

    @activity.defn
    async def close_approval_message(self, req: PurchaseRequest, channel: str, ts: str, headline: str, detail: str) -> None:
        await self.slack.update(channel, ts, f"{headline}: {money(req.amount_cents, req.currency)}", final_blocks(req, headline, detail))

    @activity.defn
    async def create_purchase_order(self, req: PurchaseRequest, idempotency_key: str, approved_by: list[str]) -> str:
        async with httpx.AsyncClient(timeout=15, transport=self.transport) as http:
            r = await http.post(f"{self.procurement_url}/purchase-orders", headers={"idempotency-key": idempotency_key},
                                json={"request": asdict(req), "amount_cents": req.amount_cents, "approved_by": approved_by})
        if 400 <= r.status_code < 500 and r.status_code != 429:
            # The procurement system said NO (bad vendor, closed budget): retrying won't help.
            raise ApplicationError(f"procurement rejected the order: {r.text[:200]}", type="RequestRejected", non_retryable=True)
        r.raise_for_status()   # 5xx / timeouts → exception → Temporal retries with the SAME key
        return r.json()["po_number"]
