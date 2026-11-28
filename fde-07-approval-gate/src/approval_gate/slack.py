"""Slack: approval messages (Block Kit), the Web API client, and request verification.

Every request Slack sends to your app carries:
    X-Slack-Request-Timestamp: 1732812345
    X-Slack-Signature:         v0=HMAC_SHA256(signing_secret, "v0:{timestamp}:{raw body}")
Verify BOTH, on the raw body, before you trust anything in it. Without this, anyone who
finds your endpoint can POST "approve" for any purchase order. The timestamp window
stops an attacker from replaying a captured, validly signed click later.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time

import httpx

from .models import PurchaseRequest
from .policy import money

MAX_SKEW_S = 300   # Slack's recommendation: reject requests older than 5 minutes


def sign(secret: str, timestamp: str, body: bytes) -> str:
    base = b"v0:" + timestamp.encode() + b":" + body
    return "v0=" + hmac.new(secret.encode(), base, hashlib.sha256).hexdigest()


def verify(secret: str, timestamp: str | None, signature: str | None, body: bytes, now: float | None = None) -> bool:
    if not timestamp or not signature or not timestamp.isdigit():
        return False
    if abs((now or time.time()) - int(timestamp)) > MAX_SKEW_S:
        return False
    return hmac.compare_digest(sign(secret, timestamp, body), signature)   # constant time


def approval_blocks(req: PurchaseRequest, workflow_id: str, rule_summary: str, note: str = "") -> list[dict]:
    lines = "\n".join(f"• {i.quantity} × {i.description} @ {money(i.unit_price_cents, req.currency)}" for i in req.items)
    value = json.dumps({"wf": workflow_id, "d": req.digest()})   # what the buttons approve, exactly
    blocks = [
        {"type": "header", "text": {"type": "plain_text", "text": f"Purchase approval: {money(req.amount_cents, req.currency)}"}},
        {"type": "section", "fields": [
            {"type": "mrkdwn", "text": f"*Vendor*\n{req.vendor}"},
            {"type": "mrkdwn", "text": f"*Requested by*\n`{req.requested_by_agent}` for <@{req.on_behalf_of}>"},
        ]},
        {"type": "section", "text": {"type": "mrkdwn", "text": f"{lines}\n\n*Why:* {req.justification}"}},
        {"type": "context", "elements": [{"type": "mrkdwn", "text": f"Rule: {rule_summary} · Request `{req.request_id}` · `{req.digest()}`"}]},
    ]
    if note:
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": note}})
    blocks.append({"type": "actions", "block_id": "decision", "elements": [
        {"type": "button", "action_id": "approve", "style": "primary", "text": {"type": "plain_text", "text": "Approve"}, "value": value,
         "confirm": {"title": {"type": "plain_text", "text": "Approve this purchase?"},
                     "text": {"type": "mrkdwn", "text": f"{money(req.amount_cents, req.currency)} to {req.vendor}. Your approval is recorded with your name."},
                     "confirm": {"type": "plain_text", "text": "Approve"}, "deny": {"type": "plain_text", "text": "Cancel"}}},
        {"type": "button", "action_id": "reject", "style": "danger", "text": {"type": "plain_text", "text": "Reject"}, "value": value},
    ]})
    return blocks


def final_blocks(req: PurchaseRequest, headline: str, detail: str) -> list[dict]:
    """The message after a decision: no buttons left to click."""
    return [
        {"type": "header", "text": {"type": "plain_text", "text": f"{headline}: {money(req.amount_cents, req.currency)}"}},
        {"type": "section", "text": {"type": "mrkdwn", "text": f"*{req.vendor}* · request `{req.request_id}`\n{detail}"}},
    ]


class SlackClient:
    """The two Web API methods we need. `api_url` points at the mock in tests and demos."""

    def __init__(self, token: str, api_url: str = "https://slack.com/api", channel: str = "#purchase-approvals",
                 transport: httpx.AsyncBaseTransport | None = None):
        self.token, self.api_url, self.channel = token, api_url.rstrip("/"), channel
        self.transport = transport   # tests pass an in-process ASGI transport to the mock

    async def _call(self, method: str, payload: dict) -> dict:
        async with httpx.AsyncClient(timeout=10, transport=self.transport) as http:
            r = await http.post(f"{self.api_url}/{method}", json=payload, headers={"authorization": f"Bearer {self.token}"})
        data = r.json()
        if not data.get("ok"):
            # Raising makes Temporal retry the activity (rate limits, outages) with backoff.
            raise RuntimeError(f"slack {method} failed: {data.get('error', r.status_code)}")
        return data

    async def post(self, text: str, blocks: list[dict], thread_ts: str | None = None) -> dict:
        payload = {"channel": self.channel, "text": text, "blocks": blocks}
        if thread_ts:
            payload["thread_ts"] = thread_ts
        return await self._call("chat.postMessage", payload)

    async def update(self, channel: str, ts: str, text: str, blocks: list[dict]) -> dict:
        return await self._call("chat.update", {"channel": channel, "ts": ts, "text": text, "blocks": blocks})
