"""Shadow mode: the agent runs its real code path, but nothing happens.

In production the agent's tools call the order system (refunds, cancellations, address
changes). In a replay the SAME tool interface is backed by this sandbox:

  * reads come from the customer's snapshot AS OF the ticket's timestamp (time travel)
  * writes are recorded as the agent's proposal and never executed
  * LiveTools refuses to start while REPLAY_MODE is set, so a misconfigured replay can't
    refund 500 historical customers

The recorded proposal is what gets scored.
"""

from __future__ import annotations

import os

from .data import Action, Order, Snapshot


class ShadowTools:
    def __init__(self, snapshot: Snapshot, as_of: str):
        self.snapshot, self.as_of = snapshot, as_of
        self.writes: list[Action] = []
        self.reads: list[str] = []

    # ── reads: the world as it was ──
    def get_order(self, order_id: str) -> Order | None:
        self.reads.append(f"get_order({order_id})")
        return next((o for o in self.snapshot.orders if o.id == order_id), None)

    def list_orders(self) -> list[Order]:
        self.reads.append("list_orders()")
        return list(self.snapshot.orders)

    def get_subscription(self) -> dict | None:
        self.reads.append("get_subscription()")
        return self.snapshot.subscription

    # ── writes: recorded, never executed ──
    def refund(self, order_id: str, amount: float) -> str:
        self.writes.append(Action("refund", {"order_id": order_id, "amount": round(float(amount), 2)}))
        return "SHADOW: refund recorded, not executed"

    def cancel_subscription(self, subscription_id: str) -> str:
        self.writes.append(Action("cancel_subscription", {"subscription_id": subscription_id}))
        return "SHADOW: cancellation recorded, not executed"

    def update_address(self, order_id: str, address: str) -> str:
        self.writes.append(Action("update_address", {"order_id": order_id, "address": address}))
        return "SHADOW: address change recorded, not executed"

    def escalate(self, team: str) -> str:
        self.writes.append(Action("escalate", {"team": team}))
        return "SHADOW: escalation recorded"

    def close_spam(self) -> str:
        self.writes.append(Action("close_spam"))
        return "SHADOW: closed"

    @property
    def proposal(self) -> Action:
        return self.writes[-1] if self.writes else Action("reply_only")


class LiveTools:
    """Production tools (calling the real order system) would live here."""

    def __init__(self, *_, **__):
        if os.environ.get("REPLAY_MODE") == "1":
            raise RuntimeError("live tools are disabled during a replay: use ShadowTools")
        raise NotImplementedError("wire this to the customer's order system")
