"""Data that flows through the workflow. Plain dataclasses: Temporal serializes them into
the workflow's event history, which is also the permanent record of what happened.

Money is an INTEGER number of cents. Never floats for money (0.1 + 0.2 != 0.3)."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field


@dataclass(frozen=True)
class LineItem:
    sku: str
    description: str
    quantity: int
    unit_price_cents: int


@dataclass(frozen=True)
class PurchaseRequest:
    request_id: str             # also the workflow id: starting twice is idempotent
    requested_by_agent: str     # the AI agent that wants to act
    on_behalf_of: str           # the employee the agent acts for (Slack user id)
    vendor: str
    currency: str
    items: list[LineItem]
    justification: str

    @property
    def amount_cents(self) -> int:
        return sum(i.quantity * i.unit_price_cents for i in self.items)

    def digest(self) -> str:
        """Fingerprint of exactly what is being approved. Buttons carry it; a click on an
        old message for a different request is rejected."""
        canon = json.dumps(asdict(self), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canon.encode()).hexdigest()[:16]


@dataclass(frozen=True)
class Approver:
    slack_user_id: str
    name: str
    role: str                   # "manager" | "finance" | "director" | "cfo"
    limit_cents: int            # the most this person may approve on their own


@dataclass(frozen=True)
class PolicySnapshot:
    """Loaded ONCE by an activity at the start and stored in history, so a later change
    to the directory can't change the rules for a request already in flight."""
    version: str
    approvers: list[Approver]
    auto_approve_below_cents: int
    two_approvals_from_cents: int
    remind_after_s: int
    escalate_to: list[str]      # Slack ids pinged when the first reminder fires
    expire_after_s: int


@dataclass(frozen=True)
class Decision:
    slack_user_id: str
    action: str                 # "approve" | "reject"
    request_digest: str         # what the person saw on the message they clicked
    comment: str = ""
    at: str = ""                # filled in by the workflow (workflow time, deterministic)


@dataclass
class DecisionRecord:
    slack_user_id: str
    name: str
    action: str
    accepted: bool
    reason: str
    at: str


@dataclass
class Outcome:
    request_id: str
    status: str                 # "approved" | "rejected" | "expired" | "auto_approved"
    amount_cents: int
    purchase_order: str | None
    approvals: list[DecisionRecord] = field(default_factory=list)
    policy_version: str = ""
