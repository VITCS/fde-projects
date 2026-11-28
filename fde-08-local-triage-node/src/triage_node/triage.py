"""The pipeline: rules → local model → merge → policy → redact → guard.

Everything here runs on the customer's hardware. The only thing that may ever leave is
`redacted_text` (or the original, when there is genuinely nothing personal in it).
"""

from __future__ import annotations

import re
import time

from .detect import merge, screen
from .llm import Backend, ModelError, ask
from .models import Category, Route, Sensitivity, Span, Ticket, TriageResult, Urgency
from .policy import decide, fallback_urgency
from .redact import EgressBlocked, guard, redact


def locate(text: str, items: list[dict]) -> tuple[list[Span], int]:
    """Find the strings the model flagged. Returns spans and how many were NOT in the text."""
    spans, missing = [], 0
    for it in items:
        needle = str(it.get("text", "")).strip()
        kind = str(it.get("kind", "OTHER")).upper()
        if len(needle) < 2:
            continue
        found = list(re.finditer(r"(?<!\w)" + re.escape(needle) + r"(?!\w)", text, re.I))
        if not found:
            missing += 1          # the model invented it, or paraphrased: ignore, but count
            continue
        spans += [Span(kind=kind, start=m.start(), end=m.end(), text=text[m.start():m.end()], source="model") for m in found]
    return spans, missing


class TriageNode:
    def __init__(self, backend: Backend, use_model: bool = True, use_rules: bool = True):
        self.backend, self.use_model, self.use_rules = backend, use_model, use_rules

    async def triage(self, t: Ticket) -> TriageResult:
        start = time.perf_counter()
        rule_spans = screen(t.text) if self.use_rules else []
        reasons: list[str] = []
        degraded, model_ms = False, 0.0

        if self.use_model:
            try:
                v, stats = await ask(self.backend, t.text)
                model_ms = stats["model_ms"]
                model_spans, missing = locate(t.text, v.pii())
                if missing:
                    reasons.append(f"ignored {missing} model item(s) not found in the text")
                category, urgency, model_level, summary = v.category, v.urgency, v.sensitivity, v.summary
            except ModelError as e:
                # Fail safe: no model, no cloud. The ticket stays inside and is queued by keywords.
                degraded, model_spans = True, []
                category, urgency, model_level = Category.general, fallback_urgency(t.text), Sensitivity.restricted
                summary = ""
                reasons.append(f"model unavailable ({e}); kept local")
        else:
            model_spans, category, urgency, summary = [], Category.general, fallback_urgency(t.text), ""
            model_level = Sensitivity.public

        spans = merge(rule_spans + model_spans, t.text)
        level, route, why = decide(model_level, category, spans)
        reasons = why + reasons

        redacted: str | None = None
        if route == Route.cloud_redacted:
            redacted = redact(t.text, spans)
        elif route == Route.cloud:
            redacted = t.text
        if redacted is not None:
            try:
                guard(redacted, spans)
            except EgressBlocked as e:
                level, route, redacted = Sensitivity.restricted, Route.local_only, None
                reasons.append(f"egress guard blocked it: {e}")
        if summary and screen(summary):
            summary = ""   # the summary may travel with routing metadata, so it must be clean too
            reasons.append("summary contained personal data; dropped")

        return TriageResult(ticket_id=t.id, category=category, urgency=urgency, sensitivity=level, route=route,
                            spans=spans, redacted_text=redacted, summary=summary, reasons=reasons,
                            model=self.backend.name if self.use_model else "rules-only",
                            latency_ms=(time.perf_counter() - start) * 1000, model_ms=model_ms, degraded=degraded)
