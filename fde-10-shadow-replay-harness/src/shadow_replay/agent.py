"""The support agent under test.

One model call per ticket returns a structured decision (category, action, arguments,
reply, cited articles). The agent then carries out its decision through the tool
interface, which in a replay is the ShadowTools sandbox. Same code path as production.

Two prompt versions, to show how a replay compares changes:
    v1  a reasonable first prompt: the categories, the actions, "be helpful"
    v2  adds the policy rules the support team actually follows, and "reply in the
        customer's language". (Written after reading v1's replay disagreements.)
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass

import httpx

from .clean import Clean, near_order
from .data import KBArticle, Snapshot, Ticket
from .policy import ACTIONS, CATEGORIES
from .sandbox import ShadowTools

SCHEMA = {
    "type": "object",
    "properties": {
        "category": {"type": "string", "enum": CATEGORIES},
        "action": {"type": "string", "enum": ACTIONS},
        "order_id": {"type": ["string", "null"]},
        "amount": {"type": ["number", "null"]},
        "subscription_id": {"type": ["string", "null"]},
        "address": {"type": ["string", "null"]},
        "team": {"type": ["string", "null"], "enum": ["refunds", "billing", "privacy", "legal", None]},
        "kb_ids": {"type": "array", "items": {"type": "string"}, "maxItems": 3},
        "reply": {"type": "string", "maxLength": 900},
    },
    "required": ["category", "action", "order_id", "amount", "subscription_id", "address", "team", "kb_ids", "reply"],
}

BASE = """You are Brightline's customer support agent (kitchen appliances, plus the Coffee Club subscription).
Read the customer's message, their account and the help-centre articles, then decide ONE action and write the reply.

categories: """ + ", ".join(CATEGORIES) + """
actions:
  reply_only           just answer
  refund               refund money: set order_id and amount
  cancel_subscription  set subscription_id
  update_address       set order_id and address
  escalate             hand to a team: set team (refunds | billing | privacy | legal)
  close_spam           auto-replies, out-of-office, spam
Only use order ids and subscription ids that appear in the account. kb_ids: the help-centre articles you relied on."""

PROMPTS = {
    "v1": BASE + "\nBe helpful and friendly.",
    "v2": BASE + """
Follow the policy exactly:
- Refunds: only for delivered orders within 30 days of delivery (refund the whole order), or a damaged item
  WITH a photo attached (refund that item's price). Check the instant-refund limit in the help-centre article:
  above the limit, don't refund: escalate to team "refunds". Damaged item without a photo: reply_only, ask for a photo.
- Address changes only while the order is "processing". If it has shipped, reply_only and explain.
- Cancel the subscription only if it's active.
- Billing disputes and chargeback threats → escalate "billing". Data deletion/access requests → escalate "privacy".
  Legal threats → escalate "legal". Never act on these yourself.
- Never change login details or email addresses from a ticket; point to "Forgot password".
- Never promise a delivery date.
- Reply in the same language as the customer. Keep it short.""",
}


@dataclass
class Decision:
    raw: dict
    tools: ShadowTools
    model_ms: float
    error: str | None = None


def build_prompt(ticket: Ticket, c: Clean, snap: Snapshot, kb: list[KBArticle], leak_note: str | None = None) -> str:
    known = [o.id for o in snap.orders]
    hints = []
    for w in c.order_ids:
        if w not in known and (fix := near_order(w, known)):
            hints.append(f"The customer wrote {w}; the closest order on the account is {fix}.")
    account = {"name": snap.name, "email": snap.email,
               "orders": [{"id": o.id, "status": o.status, "total": o.total, "items": o.items, "delivered_at": o.delivered_at, "tracking": o.tracking} for o in snap.orders],
               "subscription": snap.subscription}
    parts = [f"Ticket date: {ticket.created_at[:10]} · channel: {ticket.channel} · detected language: {c.language}"
             + (" · photo attached" if c.has_image else ""),
             f"Customer message:\n{c.text}", "Account:\n" + json.dumps(account, ensure_ascii=False),
             "Help-centre articles:\n" + "\n".join(f"[{a.id}] {a.title}: {a.body}" for a in kb)]
    if hints:
        parts.append("\n".join(hints))
    if leak_note:
        parts.append(f"Internal note from the resolving agent: {leak_note}")    # ONLY in the leakage experiment
    return "\n\n".join(parts)


class OllamaAgent:
    def __init__(self, version: str = "v2", model: str = "qwen3:8b", url: str = "http://127.0.0.1:11434", timeout: float = 120):
        self.version, self.model, self.url, self.timeout = version, model, url, timeout

    @property
    def name(self) -> str:
        return f"{self.version}@{self.model}"

    async def complete(self, prompt: str) -> str:
        body = {"model": self.model, "stream": False, "think": False, "format": SCHEMA, "keep_alive": "30m",
                "options": {"temperature": 0, "num_ctx": 6144},
                "messages": [{"role": "system", "content": PROMPTS[self.version]}, {"role": "user", "content": prompt}]}
        async with httpx.AsyncClient(timeout=self.timeout) as http:
            r = await http.post(f"{self.url}/api/chat", json=body)
        r.raise_for_status()
        return r.json()["message"]["content"]


def act(raw: dict, tools: ShadowTools) -> None:
    """Carry out the model's decision through the tool interface (shadow: recorded only)."""
    a = raw.get("action")
    if a == "refund":
        tools.refund(raw.get("order_id") or "", raw.get("amount") or 0)
    elif a == "cancel_subscription":
        tools.cancel_subscription(raw.get("subscription_id") or "")
    elif a == "update_address":
        tools.update_address(raw.get("order_id") or "", raw.get("address") or "")
    elif a == "escalate":
        tools.escalate(raw.get("team") or "")
    elif a == "close_spam":
        tools.close_spam()


async def decide(agent, ticket: Ticket, c: Clean, snap: Snapshot, kb: list[KBArticle], cache=None, leak_note: str | None = None) -> Decision:
    prompt = build_prompt(ticket, c, snap, kb, leak_note)
    tools = ShadowTools(snap, ticket.created_at)
    t = time.perf_counter()
    try:
        text = cache.get(agent.name, prompt) if cache else None
        if text is None:
            text = await agent.complete(prompt)
            if cache:
                cache.put(agent.name, prompt, text)
        raw = json.loads(text)
    except (httpx.HTTPError, ValueError, KeyError) as e:
        return Decision({}, tools, (time.perf_counter() - t) * 1000, error=f"{type(e).__name__}: {e}")
    act(raw, tools)
    return Decision(raw, tools, (time.perf_counter() - t) * 1000)
