"""The ONLY outbound path: forward a cleared ticket to a cloud model for a draft reply.

It accepts a TriageResult, not raw text, and refuses anything routed local_only. The text
it sends is `redacted_text`, already through the egress guard. The response may contain
placeholders ([NAME_1]); restoring them happens back inside the node.
"""

from __future__ import annotations

import re

import httpx

from .models import Route, TriageResult


class CloudRefused(Exception):
    pass


class CloudClient:
    def __init__(self, url: str, model: str, api_key: str = "", transport: httpx.AsyncBaseTransport | None = None):
        self.url, self.model, self.api_key, self.transport = url.rstrip("/"), model, api_key, transport

    async def draft_reply(self, r: TriageResult) -> str:
        if r.route == Route.local_only or r.redacted_text is None:
            raise CloudRefused(f"ticket {r.ticket_id} is {r.route.value}; it cannot be sent")
        body = {"model": self.model, "temperature": 0.3, "messages": [
            {"role": "system", "content": "Draft a short, polite support reply. Keep placeholders like [NAME_1] exactly as they are."},
            {"role": "user", "content": f"Category: {r.category.value}. Urgency: {r.urgency.value}.\n\n{r.redacted_text}"}]}
        async with httpx.AsyncClient(timeout=30, transport=self.transport) as http:
            resp = await http.post(f"{self.url}/chat/completions", json=body,
                                   headers={"authorization": f"Bearer {self.api_key}"} if self.api_key else {})
        resp.raise_for_status()
        return resp.json()["choices"][0]["message"]["content"]


def restore(reply: str, original: str, r: TriageResult) -> str:
    """Put the real values back into a reply, locally. Uses the same numbering as redact()."""
    from .redact import redact
    mapping: dict[str, str] = {}
    marked = redact(original, r.spans)
    # Walk both strings: each placeholder in `marked` lines up with one span in `original`.
    for s, ph in zip(sorted(r.spans, key=lambda s: s.start), re.findall(r"\[[A-Z]+_\d+\]", marked)):
        mapping.setdefault(ph, s.text)
    return re.sub(r"\[[A-Z]+_\d+\]", lambda m: mapping.get(m.group(), m.group()), reply)
