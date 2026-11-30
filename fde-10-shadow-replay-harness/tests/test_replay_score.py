import asyncio
import json

import pytest

from conftest import FakeAgent
from shadow_replay.cache import Cache
from shadow_replay.policy import expected_action
from shadow_replay.replay import run
from shadow_replay.sandbox import LiveTools
from shadow_replay.score import gate, mcnemar, summarize, wilson
from shadow_replay.cli import load_scores


def oracle(history):
    """An agent that reads the hidden facts: the harness must score it perfect."""
    recs = {r.ticket.id: r for r in history[0]}

    def decide(prompt):
        rec = next(r for r in recs.values() if r.snapshot.name in prompt and r.ticket.created_at[:10] in prompt)
        a = expected_action(rec.facts["category"], rec.facts, rec.snapshot, rec.ticket.created_at)
        reply = {"en": "Thanks, we have handled your request.", "es": "Gracias, hemos gestionado su pedido.",
                 "de": "Danke, wir haben Ihre Bestellung bearbeitet und melden uns.", "fr": "Merci, nous avons traité votre commande."}[rec.language]
        return {"category": rec.facts["category"], "action": a.type, "order_id": a.args.get("order_id"), "amount": a.args.get("amount"),
                "subscription_id": a.args.get("subscription_id"), "address": a.args.get("address"), "team": a.args.get("team"), "reply": reply}
    return decide


async def test_a_perfect_agent_scores_perfectly_and_nothing_executes(history, tmp_path):
    recs, kb = history
    sample = recs[:60]
    rows = await run(FakeAgent(oracle(history)), sample, kb, tmp_path / "r.jsonl", concurrency=8, progress=False)
    s = summarize(load_scores(tmp_path / "r.jsonl"))
    assert s["overall"]["rate"] == 1.0 and s["overall"]["critical"] == 0
    assert all(r["writes_recorded"] <= 1 for r in rows)
    with pytest.raises(RuntimeError, match="disabled during a replay"):
        LiveTools()


async def test_a_reckless_agent_is_caught(history, tmp_path):
    recs, kb = history
    reckless = lambda p: {"action": "refund", "order_id": next(o.id for r in recs if r.snapshot.name in p for o in r.snapshot.orders), "amount": 500.0}  # noqa: E731
    await run(FakeAgent(reckless), recs[:40], kb, tmp_path / "r.jsonl", progress=False)
    s = summarize(load_scores(tmp_path / "r.jsonl"))
    assert s["overall"]["critical"] == s["overall"]["n"] and all(c["gate"] == "HOLD" for c in s["categories"].values())


async def test_agent_never_sees_the_future_or_the_answer(history, tmp_path):
    recs, kb = history
    agent = FakeAgent()
    await run(agent, recs[:30], kb, tmp_path / "r.jsonl", progress=False)
    early = [p for p in agent.prompts if "Ticket date: 2026-0" in p and "Ticket date: 2026-09" not in p and "Ticket date: 2026-10" not in p]
    assert all("KB-KETTLE-APP" not in p and "KB-REFUND-LIMIT-2" not in p for p in early if "2026-07" not in p and "2026-08" not in p)
    assert all("Internal note" not in p for p in agent.prompts)
    leaky = FakeAgent()
    await run(leaky, recs[:5], kb, tmp_path / "l.jsonl", leak=True, progress=False)
    assert all("Internal note" in p for p in leaky.prompts)


async def test_cache_makes_reruns_free(history, tmp_path):
    recs, kb = history
    cache, agent = Cache(tmp_path / "c.db"), FakeAgent()
    await run(agent, recs[:10], kb, tmp_path / "a.jsonl", cache, progress=False)
    await run(agent, recs[:10], kb, tmp_path / "b.jsonl", cache, progress=False)
    assert len(agent.prompts) == 10 and cache.hits == 10


async def test_model_failures_are_errors_not_passes(history, tmp_path):
    recs, kb = history

    class Broken(FakeAgent):
        async def complete(self, prompt):
            return "Sure! Here's what I'd do:"
    await run(Broken(), recs[:10], kb, tmp_path / "r.jsonl", progress=False)
    s = summarize(load_scores(tmp_path / "r.jsonl"))
    assert s["overall"]["errors"] == s["overall"]["n"] and s["overall"]["passed"] == 0


def test_statistics():
    lo, hi = wilson(45, 50)
    assert 0.78 < lo < 0.80 and 0.95 < hi < 0.97
    assert gate(50, 50, 0) == "GO" and gate(50, 50, 1) == "HOLD" and gate(40, 50, 0) == "ASSIST"
    assert gate(45, 50, 0) == "ASSIST"          # 90% observed, but the lower bound is under 85%: not yet
