from datetime import date

import pytest

from finops_roi.ingest import ingest_otlp
from finops_roi.money import PICO, allocate, to_cents_exact, token_cost_pico
from finops_roi.otlp import parse, span


def test_token_costs_are_exact_integers():
    assert token_cost_pico(1_000_000, "3.00") == 3 * PICO
    assert token_cost_pico(1, "0.075") == 75_000          # 7.5e-8 USD, exactly
    with pytest.raises(ValueError):
        token_cost_pico(1, "0.0000001")


def test_cents_add_up_exactly():
    parts = {"a": 333_333_333_333, "b": 333_333_333_333, "c": 333_333_333_334}   # $1.00 in three parts
    cents = to_cents_exact(parts)
    assert sum(cents.values()) == 100 and sorted(cents.values()) == [33, 33, 34]


def test_shared_cost_allocation_is_exact():
    shares = allocate(1_650 * PICO, {"Finance": 7, "Claims": 2, "Legal": 1})
    assert sum(shares.values()) == 1_650 * PICO
    assert shares["Finance"] > shares["Claims"] > shares["Legal"]


def test_price_in_force_on_the_day(prices):
    before = prices.llm_cost_pico("frontier-large", date(2026, 5, 14), 0, 1_000_000)
    after = prices.llm_cost_pico("frontier-large", date(2026, 5, 15), 0, 1_000_000)
    assert (before, after) == (15 * PICO, 12 * PICO)
    assert prices.llm_cost_pico("frontier-large", date(2026, 5, 15), 0, 1_000_000, batch=True) == 6 * PICO
    with pytest.raises(KeyError):
        prices.rate("frontier-large", date(2025, 12, 31))


def _body(*spans):
    return {"resourceSpans": [{"resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "helpdesk"}}]},
                               "scopeSpans": [{"spans": list(spans)}]}]}


def _call(span_id="s1", user="u1", inp=10_000, cached=6_000, out=500, model="frontier-small"):
    return span({"span_id": span_id, "trace_id": "t1", "gen_ai.request.model": model, "gen_ai.provider.name": "provider-a",
                 "gen_ai.operation.name": "chat", "gen_ai.usage.input_tokens": inp, "gen_ai.usage.cache_read.input_tokens": cached,
                 "gen_ai.usage.output_tokens": out, "user.id": user, "app.task.id": "TCK-1"}, 1_772_000_000_000_000_000)


def test_otlp_parsing_normalises_cached_tokens():
    calls, rejected = parse(_body(_call(), {"spanId": "http1", "attributes": [{"key": "http.method", "value": {"stringValue": "GET"}}]}))
    assert rejected == [] and len(calls) == 1              # the HTTP span is not an LLM call
    c = calls[0]
    assert (c.input_tokens, c.cached_tokens, c.output_tokens, c.user_id, c.task_id) == (4_000, 6_000, 500, "u1", "TCK-1")


def test_otlp_rejects_impossible_counts():
    calls, rejected = parse(_body(_call(inp=100, cached=500)))
    assert calls == [] and "don't add up" in rejected[0]


def test_ingest_dedupes_retries_and_counts_gaps(db, prices):
    out = ingest_otlp(db, prices, _body(_call("a"), _call("a"), _call("b", user=None), _call("c", model="mystery-model")))
    assert (out["accepted"], out["duplicates"], out["unattributed"], out["unpriced"]) == (2, 1, 1, 1)
    cost = db.execute("SELECT cost_pico FROM events WHERE span_id='a'").fetchone()[0]
    assert cost == token_cost_pico(4_000, "0.80") + token_cost_pico(6_000, "0.08") + token_cost_pico(500, "4.00")
