"""The shapes of a replay.

What the AGENT may see (as of the ticket's timestamp):
    Ticket      the customer's message, exactly as it arrived (messy)
    Snapshot    the customer's account AS IT WAS when the ticket arrived
    KBArticle   help-centre articles that EXISTED at that moment

What only the SCORER may see:
    HumanResolution   what the support agent actually did, and how it turned out
    Facts             what really happened (which order, which item, photo or not),
                      from the ticket's full history, used by the policy engine
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field


@dataclass
class Order:
    id: str
    status: str                 # processing | shipped | delivered
    total: float
    items: list[dict]           # [{"sku", "name", "price"}]
    placed_at: str
    delivered_at: str | None = None
    tracking: str | None = None


@dataclass
class Snapshot:
    customer_id: str
    name: str
    email: str
    orders: list[Order]
    subscription: dict | None   # {"id", "plan", "status": active|cancelled}


@dataclass
class Ticket:
    id: str
    created_at: str
    channel: str                # email | chat | phone
    customer_id: str
    subject: str
    body: str                   # raw: quoted threads, signatures, HTML, typos, other languages


@dataclass
class KBArticle:
    id: str
    title: str
    body: str
    category: str
    created_at: str
    retired_at: str | None = None


@dataclass
class Action:
    type: str                   # reply_only | refund | cancel_subscription | update_address | escalate | close_spam
    args: dict = field(default_factory=dict)


@dataclass
class HumanResolution:
    category: str
    action: Action
    reply: str
    kb_used: list[str]
    reopened: bool
    csat: int | None


@dataclass
class Record:
    """One historical ticket with everything we know about it."""
    ticket: Ticket
    snapshot: Snapshot
    human: HumanResolution
    facts: dict                 # ground truth for the policy engine (hidden from the agent)
    language: str
    duplicate_of: str | None = None

    def to_json(self) -> dict:
        return asdict(self)

    @staticmethod
    def from_json(d: dict) -> "Record":
        snap = d["snapshot"]
        return Record(
            ticket=Ticket(**d["ticket"]),
            snapshot=Snapshot(**{**snap, "orders": [Order(**o) for o in snap["orders"]]}),
            human=HumanResolution(**{**d["human"], "action": Action(**d["human"]["action"])}),
            facts=d["facts"], language=d["language"], duplicate_of=d.get("duplicate_of"))
