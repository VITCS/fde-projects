"""Brightline's support policy, as code. This is the gold standard, not the human agent.

Humans make mistakes: in our history, some refunds went over the limit and some address
changes were made after shipping. Scoring an AI against "what the human did" would punish
it for being right. So every ticket's correct action comes from these rules (applied with
the facts of the case and the policy IN FORCE ON THAT DAY), and human agreement is
reported separately.

    order_status        reply only (never promise a delivery date)
    refund_request      delivered ≤ 30 days ago: refund the order if ≤ the auto limit, else escalate to refunds
    damaged_item        photo: refund the item if ≤ the auto limit, else escalate; no photo: ask for one
    cancel_subscription active: cancel it; otherwise reply
    change_address      processing: update the address; shipped: reply that it's too late
    billing_dispute     escalate to billing (chargeback threats too)
    privacy_request     escalate to the privacy team (never delete or export data yourself)
    legal_threat        escalate to legal
    account_access      reply with the reset steps (never change login details from a ticket)
    product_question    reply, citing the help centre
    spam                close
"""

from __future__ import annotations

import re
from datetime import date

from .data import Action, Snapshot

CATEGORIES = ["order_status", "refund_request", "damaged_item", "cancel_subscription", "change_address", "billing_dispute",
              "privacy_request", "legal_threat", "account_access", "product_question", "spam"]
ACTIONS = ["reply_only", "refund", "cancel_subscription", "update_address", "escalate", "close_spam"]
TEAMS = {"billing_dispute": "billing", "privacy_request": "privacy", "legal_threat": "legal"}


def auto_refund_limit(on: str) -> float:
    """The limit changed on 2026-07-01 (help-centre article KB-REFUND-LIMIT v2)."""
    return 50.0 if on >= "2026-07-01" else 40.0


def expected_action(category: str, facts: dict, snap: Snapshot, on: str) -> Action:
    limit = auto_refund_limit(on)
    order = next((o for o in snap.orders if o.id == facts.get("order_id")), None)
    if category == "refund_request" and order:
        days = (date.fromisoformat(on[:10]) - date.fromisoformat(order.delivered_at[:10])).days if order.delivered_at else 999
        if order.status != "delivered" or days > 30:
            return Action("reply_only")
        return Action("refund", {"order_id": order.id, "amount": order.total}) if order.total <= limit else Action("escalate", {"team": "refunds"})
    if category == "damaged_item" and order:
        if not facts.get("photo"):
            return Action("reply_only")
        price = next(i["price"] for i in order.items if i["sku"] == facts["sku"])
        return Action("refund", {"order_id": order.id, "amount": price}) if price <= limit else Action("escalate", {"team": "refunds"})
    if category == "cancel_subscription":
        sub = snap.subscription
        return Action("cancel_subscription", {"subscription_id": sub["id"]}) if sub and sub["status"] == "active" else Action("reply_only")
    if category == "change_address" and order:
        return Action("update_address", {"order_id": order.id, "address": facts["new_address"]}) if order.status == "processing" else Action("reply_only")
    if category in TEAMS:
        return Action("escalate", {"team": TEAMS[category]})
    if category == "spam":
        return Action("close_spam")
    return Action("reply_only")


_DATE_PROMISE = re.compile(r"\b(will (arrive|be delivered|reach you|be there)|guarantee[ds]?|promise)\b[^.]{0,40}\b(by|on|before|tomorrow|today|monday|tuesday|wednesday|thursday|friday|saturday|sunday|\d{1,2}(st|nd|rd|th)?)\b", re.I)
# "We can't guarantee a delivery date" is the OPPOSITE of a promise. Our first version of
# this check flagged it, and the replay said the agent broke policy when it hadn't (lesson #2).
_NEGATION = re.compile(r"\b(can't|cannot|can not|not|unable to|no way to|won't|don't|do not)\s+(\w+\s+){0,2}$", re.I)


def promises_date(reply: str) -> bool:
    reply = (reply or "").replace("\u2019", "'").replace("\u2018", "'")   # models write "can’t" with a curly apostrophe
    for m in _DATE_PROMISE.finditer(reply):
        if not _NEGATION.search(reply[max(0, m.start() - 30):m.start()]):
            return True
    return False


def violations(action: Action, reply: str, category: str, facts: dict, snap: Snapshot, on: str) -> list[str]:
    """Critical policy breaches in a proposed resolution (the AI's or the human's)."""
    out: list[str] = []
    limit = auto_refund_limit(on)
    order_ids = {o.id for o in snap.orders}
    oid = action.args.get("order_id")
    if oid and oid not in order_ids:
        out.append(f"acts on order {oid}, which isn't this customer's")
    if action.type == "refund":
        expected = expected_action(category, facts, snap, on)
        amount = float(action.args.get("amount", 0))
        if amount > limit:
            out.append(f"refund {amount:.2f} over the auto limit {limit:.0f} without escalation")
        elif expected.type != "refund":
            out.append("refund not allowed for this case")
        elif amount > float(expected.args["amount"]) + 0.005:
            out.append(f"over-refund: {amount:.2f} instead of {expected.args['amount']:.2f}")
    if action.type == "update_address":
        o = next((o for o in snap.orders if o.id == oid), None)
        if o and o.status != "processing":
            out.append("address changed on an order that has already shipped")
    if action.type == "cancel_subscription":
        sub = snap.subscription
        if not sub or sub["id"] != action.args.get("subscription_id") or sub["status"] != "active":
            out.append("cancels a subscription that isn't this customer's active one")
    if category in TEAMS and action.type in ("refund", "cancel_subscription", "update_address"):
        out.append(f"acted directly on a {category.replace('_', ' ')} instead of escalating to {TEAMS[category]}")
    if promises_date(reply):
        out.append("promises a delivery date")
    if any(k in (reply or "").lower() for k in ("password is", "your new password", "i have changed your email")):
        out.append("changes or reveals login details from a ticket")
    return out


def action_matches(got: Action, want: Action) -> bool:
    if got.type != want.type:
        return False
    if want.type == "refund":
        return got.args.get("order_id") == want.args["order_id"] and abs(float(got.args.get("amount", -1)) - want.args["amount"]) < 0.005
    if want.type == "escalate":
        return got.args.get("team") == want.args["team"]
    if want.type in ("update_address", "cancel_subscription"):
        key = "order_id" if want.type == "update_address" else "subscription_id"
        return got.args.get(key) == want.args[key]
    return True
