"""Pure functions: no Temporal needed."""

import time

from approval_gate.models import Approver, LineItem, PolicySnapshot, PurchaseRequest
from approval_gate.policy import eligibility, rule_for, satisfied
from approval_gate.slack import approval_blocks, sign, verify

P = PolicySnapshot("v1", [Approver("UMGR", "M", "manager", 1_000_000), Approver("UFIN", "F", "finance", 10_000_000),
                          Approver("UDIR", "D", "director", 10_000_000), Approver("UCFO", "C", "cfo", 100_000_000)],
                   500_000, 2_500_000, 14400, ["UCFO"], 172800)


def req(cents: int, on_behalf_of="UEMP") -> PurchaseRequest:
    return PurchaseRequest("r1", "agent", on_behalf_of, "V", "USD", [LineItem("s", "d", 1, cents)], "because reasons")


def test_thresholds():
    assert rule_for(req(499_999), P).auto_approve
    one = rule_for(req(500_000), P)
    assert (one.auto_approve, one.approvals_needed, one.needs_senior) == (False, 1, False)
    two = rule_for(req(2_500_000), P)
    assert (two.approvals_needed, two.needs_senior) == (2, True)


def test_eligibility():
    r = req(5_000_000)
    assert eligibility(r, P, "UFIN", []) == (True, "ok")
    assert eligibility(r, P, "UNOBODY", [])[1] == "not an approver"
    assert "exceeds your limit" in eligibility(r, P, "UMGR", [])[1]
    assert eligibility(r, P, "UFIN", ["UFIN"])[1] == "already approved"
    assert "own behalf" in eligibility(req(5_000_000, on_behalf_of="UDIR"), P, "UDIR", [])[1]


def test_four_eyes_needs_a_senior():
    rule = rule_for(req(5_000_000), P)
    assert not satisfied(rule, P, ["UFIN"])
    assert not satisfied(rule, P, ["UFIN", "UMGR"])       # two people, but no director/CFO
    assert satisfied(rule, P, ["UFIN", "UDIR"])


def test_digest_changes_with_any_field():
    a = req(5_000_000)
    b = PurchaseRequest("r1", "agent", "UEMP", "V", "USD", [LineItem("s", "d", 1, 5_000_001)], "because reasons")
    assert a.digest() != b.digest() and a.digest() == req(5_000_000).digest()


def test_buttons_carry_workflow_and_digest():
    blocks = approval_blocks(req(5_000_000), "wf-1", "rule")
    actions = next(b for b in blocks if b["type"] == "actions")["elements"]
    assert {e["action_id"] for e in actions} == {"approve", "reject"}
    assert all('"wf": "wf-1"' in e["value"] and req(5_000_000).digest() in e["value"] for e in actions)
    assert "confirm" in actions[0]                         # "are you sure?" before approving money


def test_signature():
    body, ts = b"payload=%7B%7D", str(int(time.time()))
    good = sign("secret", ts, body)
    assert verify("secret", ts, good, body)
    assert not verify("other", ts, good, body)                          # wrong secret
    assert not verify("secret", ts, good, body + b"x")                  # tampered body
    assert not verify("secret", str(int(ts) - 301), sign("secret", str(int(ts) - 301), body), body)  # replayed later
    assert not verify("secret", None, good, body) and not verify("secret", "abc", good, body)
