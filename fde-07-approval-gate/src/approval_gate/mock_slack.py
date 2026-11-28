"""A fake Slack: the Web API methods we call, plus a way to "click" a button.

`click()` builds exactly what Slack sends to your interactivity URL (a form-encoded
`payload` with the action, the user and the button value) and SIGNS it with the signing
secret, so the gateway's signature check is exercised for real.
"""

from __future__ import annotations

import json
import time
import urllib.parse

import httpx
from fastapi import FastAPI, Request

from .slack import sign


def create_slack() -> FastAPI:
    app = FastAPI()
    app.state.messages = {}     # ts → message
    app.state.log = []          # every call, in order
    app.state.counter = 0

    @app.post("/api/chat.postMessage")
    async def post_message(request: Request):
        body = await request.json()
        app.state.counter += 1
        ts = f"1732800000.{app.state.counter:06d}"
        msg = {"channel": "C0APPROVALS", "ts": ts, "text": body["text"], "blocks": body.get("blocks", []), "thread_ts": body.get("thread_ts")}
        app.state.messages[ts] = msg
        app.state.log.append(("postMessage", msg))
        return {"ok": True, "channel": "C0APPROVALS", "ts": ts}

    @app.post("/api/chat.update")
    async def update(request: Request):
        body = await request.json()
        msg = app.state.messages.get(body["ts"])
        if not msg:
            return {"ok": False, "error": "message_not_found"}
        msg.update(text=body["text"], blocks=body.get("blocks", []))
        app.state.log.append(("update", dict(msg)))
        return {"ok": True, "channel": body["channel"], "ts": body["ts"]}

    @app.get("/api/_messages")
    async def messages():
        """Not a Slack API: lets demos and scripts see what was posted."""
        return list(app.state.messages.values())

    return app


def button_value(message: dict, action_id: str) -> str:
    for b in message["blocks"]:
        if b.get("type") == "actions":
            for e in b["elements"]:
                if e["action_id"] == action_id:
                    return e["value"]
    raise LookupError(f"no {action_id} button on this message (already decided?)")


def interaction_body(message: dict, action_id: str, user_id: str, value: str | None = None) -> bytes:
    payload = {
        "type": "block_actions",
        "user": {"id": user_id, "username": user_id.lower()},
        "container": {"type": "message", "message_ts": message["ts"], "channel_id": message["channel"]},
        "channel": {"id": message["channel"]},
        "message": {"ts": message["ts"]},
        "actions": [{"action_id": action_id, "block_id": "decision", "value": value or button_value(message, action_id),
                     "type": "button", "action_ts": f"{time.time():.6f}"}],
    }
    return urllib.parse.urlencode({"payload": json.dumps(payload)}).encode()


async def click(gateway: httpx.AsyncClient, message: dict, action_id: str, user_id: str, secret: str,
                timestamp: int | None = None, value: str | None = None) -> httpx.Response:
    body = interaction_body(message, action_id, user_id, value)
    ts = str(timestamp or int(time.time()))
    return await gateway.post("/slack/interactions", content=body, headers={
        "content-type": "application/x-www-form-urlencoded",
        "x-slack-request-timestamp": ts,
        "x-slack-signature": sign(secret, ts, body),
    })
