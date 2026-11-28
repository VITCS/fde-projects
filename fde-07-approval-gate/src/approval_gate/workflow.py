"""The approval gate, as a Temporal workflow.

A workflow is code whose STATE survives crashes. Temporal records every step (activity
results, timers, signals) in an event history. If the worker running it dies, any other
worker replays that history through the same code and continues exactly where it was,
even if it was "waiting for a human" for three days.

For replay to work, workflow code must be DETERMINISTIC:
  * time comes from workflow.now(), not datetime.now()
  * waiting uses workflow timers / wait_condition, not asyncio.sleep on the wall clock
  * anything that touches the world (Slack, HTTP, files) is an ACTIVITY
  * policy decisions use pure functions and a policy snapshot stored in history

The human's click arrives as a SIGNAL: the Temporal server stores it durably the moment
it's sent, even if no worker is running, and delivers it when one comes back.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from . import policy
    from .activities import Activities
    from .models import Decision, DecisionRecord, Outcome, PolicySnapshot, PurchaseRequest
    from .policy import money

SLACK_CALL = dict(start_to_close_timeout=timedelta(seconds=30),
                  retry_policy=RetryPolicy(initial_interval=timedelta(seconds=1), maximum_interval=timedelta(minutes=1)))
PO_CALL = dict(start_to_close_timeout=timedelta(seconds=30),
               retry_policy=RetryPolicy(initial_interval=timedelta(seconds=2), maximum_interval=timedelta(minutes=5),
                                        non_retryable_error_types=["RequestRejected"]))


@workflow.defn
class PurchaseApprovalWorkflow:
    def __init__(self) -> None:
        self.req: PurchaseRequest | None = None
        self.policy: PolicySnapshot | None = None
        self.message: dict | None = None
        self.status = "starting"
        self.approved_by: list[str] = []
        self.rejected_by: str | None = None
        self.records: list[DecisionRecord] = []
        self.po: str | None = None
        self._seen = 0           # how many decisions the main loop has already reacted to

    @workflow.run
    async def run(self, req: PurchaseRequest) -> Outcome:
        self.req = req
        wid = workflow.info().workflow_id
        self.policy = await workflow.execute_activity_method(Activities.load_policy, **SLACK_CALL)
        rule = policy.rule_for(req, self.policy)

        if rule.auto_approve:
            self.status = "ordering"
            self.po = await workflow.execute_activity_method(Activities.create_purchase_order, args=[req, f"po-{wid}", []], **PO_CALL)
            self.status = "auto_approved"
            return self._outcome("auto_approved")

        self.message = await workflow.execute_activity_method(Activities.post_approval_request, args=[req, wid, rule.summary], **SLACK_CALL)
        self.status = "waiting_for_approval"

        started = workflow.now()
        expire_at = started + timedelta(seconds=self.policy.expire_after_s)
        remind_at = started + timedelta(seconds=self.policy.remind_after_s)
        reminded = False

        while not self._done(rule):
            wake = expire_at if reminded else min(remind_at, expire_at)
            try:
                # Wake up when the decision is complete OR a new click arrived, or at the next timer.
                # This can wait for days; it costs nothing while waiting and survives restarts.
                await workflow.wait_condition(lambda: self._done(rule) or len(self.records) > self._seen,
                                              timeout=max(wake - workflow.now(), timedelta(seconds=1)))
            except asyncio.TimeoutError:
                if workflow.now() >= expire_at:
                    # Nobody decided in time: the safe default is NO.
                    self.status = "expired"
                    await workflow.execute_activity_method(Activities.close_approval_message,
                        args=[req, self.message["channel"], self.message["ts"], "Expired, not approved",
                              f"No decision within {self.policy.expire_after_s // 3600} h. Rejected automatically; the agent was told."], **SLACK_CALL)
                    return self._outcome("expired")
                await workflow.execute_activity_method(Activities.post_reminder,
                    args=[req, self.message["ts"], self.policy.escalate_to, int((workflow.now() - started).total_seconds())], **SLACK_CALL)
                reminded = True
                continue

            if len(self.records) > self._seen and not self._done(rule):
                # A valid partial approval (or an ignored click): show progress on the message.
                self._seen = len(self.records)
                accepted = [r for r in self.records if r.accepted and r.action == "approve"]
                if accepted:
                    note = "✅ Approved by " + ", ".join(f"<@{r.slack_user_id}>" for r in accepted) + \
                           f" · waiting for {rule.approvals_needed - len(accepted) or 1} more" + (" (a director or CFO)" if rule.needs_senior else "")
                    await workflow.execute_activity_method(Activities.update_approval_message,
                        args=[req, self.message["channel"], self.message["ts"], wid, rule.summary, note], **SLACK_CALL)

        if self.rejected_by:
            self.status = "rejected"
            r = next(r for r in self.records if r.accepted and r.action == "reject")
            await workflow.execute_activity_method(Activities.close_approval_message,
                args=[req, self.message["channel"], self.message["ts"], "Rejected", f"Rejected by <@{r.slack_user_id}> at {r.at}. {r.reason}"], **SLACK_CALL)
            return self._outcome("rejected")

        self.status = "ordering"
        # Same key on every retry: the procurement system creates the PO at most once.
        self.po = await workflow.execute_activity_method(Activities.create_purchase_order,
            args=[req, f"po-{wid}", list(self.approved_by)], **PO_CALL)
        self.status = "approved"
        who = ", ".join(f"<@{u}>" for u in self.approved_by)
        await workflow.execute_activity_method(Activities.close_approval_message,
            args=[req, self.message["channel"], self.message["ts"], "Approved", f"Approved by {who}. Purchase order *{self.po}* created."], **SLACK_CALL)
        return self._outcome("approved")

    @workflow.signal
    async def decide(self, d: Decision) -> None:
        # A click can arrive before the message even exists (signal-with-start, fast humans).
        await workflow.wait_condition(lambda: self.policy is not None and self.req is not None)
        assert self.req and self.policy
        now = workflow.now().isoformat(timespec="seconds")
        who = policy.find(self.policy, d.slack_user_id)
        name = who.name if who else d.slack_user_id

        def record(accepted: bool, reason: str) -> None:
            self.records.append(DecisionRecord(d.slack_user_id, name, d.action, accepted, reason, now))

        # Every check is repeated here, even though the gateway checked too: the workflow
        # is the system of record, and signals can come from anywhere with server access.
        if self.status != "waiting_for_approval":
            return record(False, f"ignored: request is {self.status}")
        if d.request_digest != self.req.digest():
            return record(False, "ignored: the message clicked was for a different version of this request")
        if d.action not in ("approve", "reject"):
            return record(False, f"ignored: unknown action {d.action}")
        ok, reason = policy.eligibility(self.req, self.policy, d.slack_user_id, self.approved_by)
        if not ok and not (d.action == "reject" and reason == "already approved"):
            return record(False, f"ignored: {reason}")
        if d.action == "reject":
            self.rejected_by = d.slack_user_id
            return record(True, d.comment or "rejected")
        self.approved_by.append(d.slack_user_id)
        record(True, d.comment or "approved")

    @workflow.query
    def state(self) -> dict:
        """Read-only view for the agent and dashboards. Answered from workflow memory."""
        return {
            "status": self.status,
            "digest": self.req.digest() if self.req else None,
            "amount": money(self.req.amount_cents, self.req.currency) if self.req else None,
            "approved_by": self.approved_by,
            "rejected_by": self.rejected_by,
            "purchase_order": self.po,
            "decisions": [r.__dict__ for r in self.records],
        }

    def _done(self, rule: policy.Rule) -> bool:
        assert self.policy
        return self.rejected_by is not None or policy.satisfied(rule, self.policy, self.approved_by)

    def _outcome(self, status: str) -> Outcome:
        assert self.req and self.policy
        return Outcome(self.req.request_id, status, self.req.amount_cents, self.po,
                       [r for r in self.records if r.accepted], self.policy.version)
