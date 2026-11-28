"""The workflow end to end, through the real gateway and signed Slack clicks."""

import asyncio
import json
from datetime import timedelta

import pytest
from temporalio.worker import Replayer

from approval_gate.mock_slack import click
from approval_gate.workflow import PurchaseApprovalWorkflow

SECRET = "dev-signing-secret"
FIN, DIR, CFO, MGR, REQUESTER = "U0FIN0001", "U0DIR0001", "U0CFO0001", "U0MGR0001", "U0OPS0001"


async def test_two_approvals_create_exactly_one_po(rig):
    body = rig.request()
    async with rig.worker():
        assert (await rig.submit(body)).status_code == 202
        msg = await rig.message()
        await click(rig.gw, msg, "approve", FIN, SECRET)
        st = await rig.until(body["request_id"], lambda s: s.get("approved_by") == [FIN])
        assert st["status"] == "waiting_for_approval"
        await rig.until(body["request_id"], lambda s: "waiting for 1 more" in json.dumps(rig.slack.state.messages))
        await click(rig.gw, msg, "approve", DIR, SECRET)
        out = await rig.result(body["request_id"])
    assert out.status == "approved" and out.purchase_order == "PO-4500017000"
    assert [a.slack_user_id for a in out.approvals] == [FIN, DIR]
    assert len(rig.erp.state.orders) == 1
    final = rig.slack.state.messages[msg["ts"]]
    assert final["text"].startswith("Approved") and not any(b["type"] == "actions" for b in final["blocks"])


async def test_ineligible_clicks_are_recorded_but_do_not_count(rig):
    body = rig.request()
    async with rig.worker():
        await rig.submit(body)
        msg = await rig.message()
        for uid in (MGR, REQUESTER, "U0RANDOM1", FIN, FIN):    # over limit, self, stranger, ok, duplicate
            await click(rig.gw, msg, "approve", uid, SECRET)
        st = await rig.until(body["request_id"], lambda s: len(s.get("decisions", [])) == 5)
        # Let the "waiting for 1 more" message update finish before the worker stops.
        await rig.until(body["request_id"], lambda s: "waiting for 1 more" in json.dumps(rig.slack.state.messages))
    reasons = [d["reason"] for d in st["decisions"]]
    assert "exceeds your limit" in reasons[0] and "own behalf" in reasons[1]
    assert reasons[2] == "ignored: not an approver" and reasons[3] == "approved" and reasons[4] == "ignored: already approved"
    assert st["approved_by"] == [FIN] and st["status"] == "waiting_for_approval"
    assert not rig.erp.state.orders


async def test_one_rejection_ends_it(rig):
    body = rig.request()
    async with rig.worker():
        await rig.submit(body)
        msg = await rig.message()
        await click(rig.gw, msg, "approve", FIN, SECRET)
        await click(rig.gw, msg, "reject", FIN, SECRET)        # an approver may change their mind to NO
        out = await rig.result(body["request_id"])
    assert out.status == "rejected" and out.purchase_order is None and not rig.erp.state.orders
    assert rig.slack.state.messages[msg["ts"]]["text"].startswith("Rejected")


async def test_digest_mismatch_is_ignored(rig):
    body = rig.request()
    async with rig.worker():
        await rig.submit(body)
        msg = await rig.message()
        wf = json.loads(msg["blocks"][-1]["elements"][0]["value"])["wf"]
        forged = json.dumps({"wf": wf, "d": "0000000000000000"})   # a click from an old/other version
        await click(rig.gw, msg, "approve", CFO, SECRET, value=forged)
        st = await rig.until(body["request_id"], lambda s: s.get("decisions"))
    assert "different version" in st["decisions"][0]["reason"] and st["approved_by"] == []


async def test_bad_signature_never_reaches_temporal(rig):
    body = rig.request()
    async with rig.worker():
        await rig.submit(body)
        msg = await rig.message()
        r = await click(rig.gw, msg, "approve", CFO, "attacker-guessed-secret")
        assert r.status_code == 401
        import time
        r = await click(rig.gw, msg, "approve", CFO, SECRET, timestamp=int(time.time()) - 600)
        assert r.status_code == 401
        await asyncio.sleep(0.3)
        st = await rig.state(body["request_id"])
    assert st["decisions"] == []


async def test_reminder_then_expiry_fails_safe(rig):
    body = rig.request()
    async with rig.worker():
        await rig.submit(body)
        msg = await rig.message()
        out = await rig.result(body["request_id"])     # time skips 4 h (reminder), then 48 h
    assert out.status == "expired" and not rig.erp.state.orders
    posts = [m for kind, m in rig.slack.state.log if kind == "postMessage"]
    assert len(posts) == 2 and posts[1]["thread_ts"] == msg["ts"] and f"<@{CFO}>" in posts[1]["text"]
    assert rig.slack.state.messages[msg["ts"]]["text"].startswith("Expired")
    # The timeline is in Temporal's history, in workflow time:
    hist = await rig.handle(body["request_id"]).fetch_history()
    span = hist.events[-1].event_time.ToDatetime() - hist.events[0].event_time.ToDatetime()
    assert timedelta(hours=48) <= span < timedelta(hours=49)


async def test_po_service_flaky_still_exactly_one_po(rig):
    rig.erp.state.fail_next = 2            # two 503s
    rig.erp.state.drop_after_commit = 1    # then: order saved, response lost
    body = rig.request()
    async with rig.worker():
        await rig.submit(body)
        msg = await rig.message()
        await click(rig.gw, msg, "approve", FIN, SECRET)
        await click(rig.gw, msg, "approve", CFO, SECRET)
        out = await rig.result(body["request_id"])
    assert out.status == "approved"
    assert rig.erp.state.calls == 4        # 503, 503, 504-after-commit, 200 (replayed from the key)
    assert len(rig.erp.state.orders) == 1


async def test_small_amount_is_auto_approved(rig):
    body = rig.request(items=[{"sku": "K", "description": "Keyboard", "quantity": 10, "unit_price_cents": 15000}])
    async with rig.worker():
        await rig.submit(body)
        out = await rig.result(body["request_id"])
    assert out.status == "auto_approved" and out.purchase_order and not rig.slack.state.messages


async def test_idempotent_submit(rig):
    body = rig.request()
    async with rig.worker():
        assert (await rig.submit(body)).status_code == 202
        again = await rig.submit(body)
        assert again.status_code == 200 and again.json()["duplicate"] is True
        changed = dict(body, vendor="Someone Else Ltd")
        assert (await rig.submit(changed)).status_code == 409
        assert (await rig.gw.post("/agent/purchase-requests", json=body, headers={"authorization": "Bearer nope"})).status_code == 401
        await rig.message()
    assert len(rig.slack.state.messages) == 1


async def test_signal_is_kept_while_no_worker_runs(rig):
    """The core promise, in miniature: click while every worker is down."""
    body = rig.request()
    # max_cached_workflows=0: no "sticky" hand-back to this worker after it's gone. In
    # production the server falls back to the shared queue after a few seconds; the
    # test server's frozen clock never gets there, so we skip that step here.
    async with rig.worker(max_cached_workflows=0):
        await rig.submit(body)
        msg = await rig.message()
    # Worker is gone now. The gateway still accepts clicks; Temporal stores the signals.
    r1 = await click(rig.gw, msg, "approve", FIN, SECRET)
    r2 = await click(rig.gw, msg, "approve", DIR, SECRET)
    assert r1.status_code == r2.status_code == 200
    st = await rig.state(body["request_id"])
    assert st["status"] == "running" and "no worker" in st["detail"]
    assert not rig.erp.state.orders
    async with rig.worker():                                   # a new worker replays and continues
        out = await rig.result(body["request_id"])
    assert out.status == "approved" and len(rig.erp.state.orders) == 1


async def test_replay_is_deterministic(rig):
    body = rig.request()
    async with rig.worker():
        await rig.submit(body)
        msg = await rig.message()
        await click(rig.gw, msg, "approve", MGR, SECRET)
        await click(rig.gw, msg, "approve", FIN, SECRET)
        await click(rig.gw, msg, "approve", CFO, SECRET)
        await rig.result(body["request_id"])
    history = await rig.handle(body["request_id"]).fetch_history()
    # Fails with a NondeterminismError if the workflow code took a different path on replay.
    await Replayer(workflows=[PurchaseApprovalWorkflow]).replay_workflow(history)
