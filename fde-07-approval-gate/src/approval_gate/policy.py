"""The approval rules. PURE functions: no clock, no I/O, no randomness, so they can run
inside a Temporal workflow (which must be deterministic) AND in the Slack gateway for an
instant answer to the person who clicked.

    below auto_approve_below_cents        → no human needed
    up to two_approvals_from_cents        → 1 approver whose limit covers the amount
    at or above two_approvals_from_cents  → 2 DIFFERENT approvers ("four eyes"),
                                            at least one director or CFO
Always:
    * the person the agent acts for can't approve their own request (segregation of duties)
    * nobody counts twice
    * one rejection by an eligible approver ends the request
"""

from __future__ import annotations

from dataclasses import dataclass

from .models import Approver, PolicySnapshot, PurchaseRequest

SENIOR = {"director", "cfo"}


@dataclass(frozen=True)
class Rule:
    approvals_needed: int
    needs_senior: bool
    auto_approve: bool
    summary: str


def rule_for(req: PurchaseRequest, p: PolicySnapshot) -> Rule:
    amount = req.amount_cents
    if amount < p.auto_approve_below_cents:
        return Rule(0, False, True, f"auto-approved: under {money(p.auto_approve_below_cents)}")
    if amount >= p.two_approvals_from_cents:
        return Rule(2, True, False, f"2 approvers, one a director or CFO (≥ {money(p.two_approvals_from_cents)})")
    return Rule(1, False, False, "1 approver whose limit covers the amount")


def find(p: PolicySnapshot, slack_user_id: str) -> Approver | None:
    return next((a for a in p.approvers if a.slack_user_id == slack_user_id), None)


def eligibility(req: PurchaseRequest, p: PolicySnapshot, slack_user_id: str, already_approved: list[str]) -> tuple[bool, str]:
    who = find(p, slack_user_id)
    if who is None:
        return False, "not an approver"
    if slack_user_id == req.on_behalf_of:
        return False, "can't approve a request made on your own behalf"
    if slack_user_id in already_approved:
        return False, "already approved"
    if who.limit_cents < req.amount_cents:
        return False, f"amount {money(req.amount_cents)} exceeds your limit of {money(who.limit_cents)}"
    return True, "ok"


def satisfied(rule: Rule, p: PolicySnapshot, approved_by: list[str]) -> bool:
    if len(approved_by) < rule.approvals_needed:
        return False
    if rule.needs_senior:
        return any((a := find(p, uid)) and a.role in SENIOR for uid in approved_by)
    return True


def money(cents: int, currency: str = "USD") -> str:
    return f"{currency} {cents / 100:,.2f}"
