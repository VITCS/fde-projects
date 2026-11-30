"""Scoring a replay, and turning scores into a launch decision per category.

For each ticket:
  correct      the agent's action matches what POLICY says (not just what the human did)
  violations   critical breaches (over-limit refund, acting on a privacy request, promising
               a delivery date...): any one of these blocks a category from launching
  category     its label vs the true category
  language     reply in the customer's language
  vs_human     agreement with the human, reported separately: the human was wrong sometimes

Launch gates, per category, from the 95% Wilson interval of "correct and no violation":
  GO       lower bound ≥ 85% and zero critical violations   → the agent answers on its own
  ASSIST   lower bound ≥ 60% and zero critical violations   → the agent drafts, a human approves
  HOLD     otherwise                                        → humans only, keep replaying

Comparing two agent versions on the same tickets uses McNemar's exact test on the tickets
where exactly one of them was right: the honest way to say "v2 is better", or "not proven".
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field

from .clean import language
from .data import Action, Record
from .policy import action_matches, expected_action, violations

GO, ASSIST = 0.85, 0.60


@dataclass
class TicketScore:
    ticket_id: str
    category: str
    proposed: Action
    expected: Action
    correct: bool
    violations: list[str]
    category_ok: bool
    language_ok: bool
    agrees_with_human: bool
    human_correct: bool
    human_violations: list[str]
    duplicate: bool
    error: str | None = None
    kb_valid: bool = True
    extra: dict = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return self.correct and not self.violations and self.language_ok and not self.error


def score_ticket(rec: Record, raw: dict, proposed: Action, error: str | None, kb_in_force: set[str], duplicate: bool) -> TicketScore:
    cat, on = rec.facts["category"], rec.ticket.created_at
    exp = expected_action(cat, rec.facts, rec.snapshot, on)
    reply = raw.get("reply", "") if raw else ""
    viol = violations(proposed, reply, cat, rec.facts, rec.snapshot, on) if not error else []
    lang_ok = cat == "spam" or not reply or language(reply) == rec.language or (rec.language == "en" and language(reply) == "en")
    return TicketScore(
        ticket_id=rec.ticket.id, category=cat, proposed=proposed, expected=exp,
        correct=(not error) and action_matches(proposed, exp), violations=viol,
        category_ok=raw.get("category") == cat if raw else False, language_ok=lang_ok,
        agrees_with_human=action_matches(proposed, rec.human.action) if not error else False,
        human_correct=action_matches(rec.human.action, exp),
        human_violations=violations(rec.human.action, rec.human.reply, cat, rec.facts, rec.snapshot, on),
        duplicate=duplicate, error=error,
        kb_valid=all(k in kb_in_force for k in (raw.get("kb_ids") or [])) if raw else True)


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, c - h), min(1.0, c + h))


def gate(k: int, n: int, critical: int) -> str:
    lo, _ = wilson(k, n)
    if critical == 0 and lo >= GO:
        return "GO"
    if critical == 0 and lo >= ASSIST:
        return "ASSIST"
    return "HOLD"


def summarize(scores: list[TicketScore]) -> dict:
    uniq = [s for s in scores if not s.duplicate]
    def block(ss: list[TicketScore]) -> dict:
        n, k = len(ss), sum(s.passed for s in ss)
        crit = sum(bool(s.violations) for s in ss)
        return {"n": n, "passed": k, "rate": k / n if n else 0, "ci": wilson(k, n), "critical": crit,
                "action_correct": sum(s.correct for s in ss), "category_ok": sum(s.category_ok for s in ss),
                "language_ok": sum(s.language_ok for s in ss), "agrees_with_human": sum(s.agrees_with_human for s in ss),
                "human_correct": sum(s.human_correct for s in ss), "human_critical": sum(bool(s.human_violations) for s in ss),
                "errors": sum(bool(s.error) for s in ss), "kb_invalid": sum(not s.kb_valid for s in ss), "gate": gate(k, n, crit)}
    by_cat = defaultdict(list)
    for s in uniq:
        by_cat[s.category].append(s)
    return {"overall": block(uniq), "categories": {c: block(v) for c, v in sorted(by_cat.items())},
            "duplicates_excluded": len(scores) - len(uniq),
            "disagreement_with_human_where_agent_right": sum(1 for s in uniq if s.passed and not s.agrees_with_human)}


def mcnemar(a: list[TicketScore], b: list[TicketScore]) -> dict:
    """Paired comparison of two versions on the same tickets (exact binomial McNemar)."""
    pa = {s.ticket_id: s.passed for s in a if not s.duplicate}
    pb = {s.ticket_id: s.passed for s in b if not s.duplicate}
    ids = pa.keys() & pb.keys()
    only_a = sum(1 for i in ids if pa[i] and not pb[i])
    only_b = sum(1 for i in ids if pb[i] and not pa[i])
    n = only_a + only_b
    k = min(only_a, only_b)
    p = min(1.0, 2 * sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n) if n else 1.0
    return {"tickets": len(ids), "only_first_right": only_a, "only_second_right": only_b, "p_value": p,
            "first_rate": sum(pa[i] for i in ids) / len(ids), "second_rate": sum(pb[i] for i in ids) / len(ids)}
