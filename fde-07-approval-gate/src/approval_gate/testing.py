"""In-process wiring for tests and the demo: route HTTP calls by host name to ASGI apps,
so the worker's Slack and procurement calls hit the mocks without opening any ports."""

from __future__ import annotations

import httpx


class HostRouter(httpx.AsyncBaseTransport):
    def __init__(self, apps: dict):
        self.transports = {host: httpx.ASGITransport(app=app) for host, app in apps.items()}

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return await self.transports[request.url.host].handle_async_request(request)


SAMPLE_REQUEST = {
    "request_id": "agent-po-2026-1128-0001",
    "on_behalf_of": "U0OPS0001",
    "vendor": "Northwind Devices Ltd",
    "currency": "USD",
    "items": [{"sku": "NW-LT-32", "description": "Developer laptop, 32 GB", "quantity": 25, "unit_price_cents": 200000}],
    "justification": "Q1 onboarding: 25 engineers start Jan 6. Quote NW-88213 valid until Dec 5.",
}


def render(msg: dict) -> str:
    """A Slack message as plain text, for terminals."""
    out = []
    for b in msg.get("blocks", []):
        t = b.get("type")
        if t == "header":
            out.append(f"┃ {b['text']['text']}")
        elif t == "section":
            if "fields" in b:
                out.append("┃ " + "   ".join(f["text"].replace("\n", ": ") for f in b["fields"]))
            if "text" in b:
                out += ["┃ " + line for line in b["text"]["text"].splitlines()]
        elif t == "context":
            out.append("┃ " + " ".join(e["text"] for e in b["elements"]))
        elif t == "actions":
            out.append("┃ " + "  ".join(f"[ {e['text']['text']} ]" for e in b["elements"]))
    return "\n".join(out)
