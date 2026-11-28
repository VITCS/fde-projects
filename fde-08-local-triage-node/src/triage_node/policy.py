"""Where a ticket may go. Deterministic rules decide; the model only advises.

    restricted   → local_only       (health, legal, credentials, minors: never leaves)
    confidential → cloud_redacted   (personal data replaced by placeholders first)
    public       → cloud            (nothing personal in it)

Two invariants:
  1. Sensitivity can only go UP. The model can make a ticket more sensitive, never less:
     if rules find an SSN, a model saying "public" doesn't matter.
  2. When in doubt, stay local. Model down, slow or talking nonsense → local_only.
"""

from __future__ import annotations

import re

from .models import Category, Route, Sensitivity, Span, Urgency

RULE_FLOOR = {"SSN": Sensitivity.confidential, "CARD": Sensitivity.confidential, "IBAN": Sensitivity.confidential,
              "ACCOUNT": Sensitivity.confidential, "EMAIL": Sensitivity.confidential, "PHONE": Sensitivity.confidential,
              "DOB": Sensitivity.confidential, "MRN": Sensitivity.restricted, "MINOR": Sensitivity.restricted,
              "NAME": Sensitivity.confidential, "ADDRESS": Sensitivity.confidential, "OTHER": Sensitivity.confidential,
              "HEALTH": Sensitivity.restricted, "CREDENTIAL": Sensitivity.restricted}
CATEGORY_FLOOR = {Category.medical_claim: Sensitivity.restricted, Category.legal: Sensitivity.restricted}
ROUTE = {Sensitivity.public: Route.cloud, Sensitivity.confidential: Route.cloud_redacted, Sensitivity.restricted: Route.local_only}

# Used only when the model is unavailable: crude, but enough to queue the ticket sensibly.
_URGENT = re.compile(r"\b(urgent|asap|immediately|fraud|stolen|unauthori[sz]ed|locked out|breach|outage|emergency)\b", re.I)


def raise_to(current: Sensitivity, floor: Sensitivity) -> Sensitivity:
    return floor if floor.rank > current.rank else current


def decide(model_sensitivity: Sensitivity, category: Category, spans: list[Span]) -> tuple[Sensitivity, Route, list[str]]:
    reasons = [f"model says {model_sensitivity.value}"]
    level = model_sensitivity
    for s in spans:
        floor = RULE_FLOOR.get(s.kind, Sensitivity.confidential)
        if floor.rank > level.rank:
            reasons.append(f"raised to {floor.value}: {s.kind} found by {s.source}")
            level = floor
    cat_floor = CATEGORY_FLOOR.get(category)
    if cat_floor and cat_floor.rank > level.rank:
        reasons.append(f"raised to {cat_floor.value}: category {category.value}")
        level = cat_floor
    return level, ROUTE[level], reasons


def fallback_urgency(text: str) -> Urgency:
    return Urgency.high if _URGENT.search(text) else Urgency.normal
