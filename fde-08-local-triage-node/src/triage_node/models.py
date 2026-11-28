"""What flows through the node.

A ticket comes in. The node decides three things about it, locally:
  * WHAT it is (category, urgency): the triage
  * WHAT'S SENSITIVE in it (PII spans): the screen
  * WHERE it may go (route): local only, redacted to the cloud, or to the cloud as-is
"""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field


class Category(str, Enum):
    billing = "billing"
    technical = "technical"
    account_access = "account_access"
    medical_claim = "medical_claim"
    fraud_report = "fraud_report"
    legal = "legal"
    general = "general"


class Urgency(str, Enum):
    low = "low"
    normal = "normal"
    high = "high"
    critical = "critical"


class Sensitivity(str, Enum):
    """Ordered from least to most sensitive. Only ever RAISED by the policy, never lowered."""
    public = "public"              # no personal data
    confidential = "confidential"  # personal data that can be redacted
    restricted = "restricted"      # health, legal, credentials, minors: must not leave at all

    @property
    def rank(self) -> int:
        return ["public", "confidential", "restricted"].index(self.value)


class Route(str, Enum):
    cloud = "cloud"                    # send as-is
    cloud_redacted = "cloud_redacted"  # send with PII replaced by placeholders
    local_only = "local_only"          # never leaves the customer's network


class Ticket(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    text: str = Field(min_length=1, max_length=8000)
    channel: str = "email"


class Span(BaseModel):
    kind: str          # SSN, CARD, IBAN, EMAIL, PHONE, DOB, MRN, ACCOUNT, NAME, ADDRESS, HEALTH, CREDENTIAL, OTHER
    start: int
    end: int
    text: str
    source: str        # "rules" | "model"


class ModelVerdict(BaseModel):
    """Exactly what the local model must return (enforced with a JSON schema)."""
    category: Category
    urgency: Urgency
    sensitivity: Sensitivity
    people: list[str] = Field(default_factory=list)
    addresses: list[str] = Field(default_factory=list)
    health: list[str] = Field(default_factory=list)
    secrets: list[str] = Field(default_factory=list)
    ids: list[str] = Field(default_factory=list)
    birthdates: list[str] = Field(default_factory=list)
    summary: str = ""                               # one line, written WITHOUT personal data

    def pii(self) -> list[dict]:
        from .llm import PII_FIELDS
        return [{"kind": kind, "text": t} for f, (kind, _) in PII_FIELDS.items() for t in getattr(self, f)]


class TriageResult(BaseModel):
    ticket_id: str
    category: Category
    urgency: Urgency
    sensitivity: Sensitivity
    route: Route
    spans: list[Span]
    redacted_text: str | None      # what may leave, if anything
    summary: str
    reasons: list[str]             # why this route: the audit trail
    model: str
    latency_ms: float
    model_ms: float
    degraded: bool = False         # the model failed and the fail-safe decided
