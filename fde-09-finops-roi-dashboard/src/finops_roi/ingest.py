"""Ingest: telemetry in, exact cost attached, duplicates dropped, quality counted.

OpenTelemetry exporters retry on timeouts, so the same span can arrive twice. The span id
is the primary key; a second copy is counted as a duplicate and ignored. Cost is computed
ONCE at ingest with the price in force at the call's timestamp, and stored, so a later
price-book change can't silently rewrite history (re-price explicitly if you must).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from .otlp import LLMCall, parse
from .pricing import PriceBook
from .store import bump


def store_calls(db: sqlite3.Connection, prices: PriceBook, calls: list[LLMCall]) -> dict:
    stats = {"accepted": 0, "duplicates": 0, "unpriced": 0, "unattributed": 0}
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for c in calls:
        day = c.ts.date().isoformat()
        try:
            cost = prices.llm_cost_pico(c.model, c.ts.date(), c.input_tokens, c.output_tokens, c.cached_tokens, c.cache_write_tokens, c.batch)
        except KeyError:
            stats["unpriced"] += 1
            bump(db, day, "unpriced_model")
            continue
        cur = db.execute(
            """INSERT OR IGNORE INTO events (span_id, trace_id, ts, day, user_id, model, provider, operation, input_tokens,
               output_tokens, cached_tokens, cache_write_tokens, batch, workflow, task_id, cost_pico, received_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (c.span_id, c.trace_id, c.ts.isoformat(), day, c.user_id, c.model, c.provider, c.operation, c.input_tokens,
             c.output_tokens, c.cached_tokens, c.cache_write_tokens, int(c.batch), c.workflow, c.task_id, cost, now))
        if cur.rowcount == 0:
            stats["duplicates"] += 1
            bump(db, day, "duplicate_span")
            continue
        stats["accepted"] += 1
        bump(db, day, "llm_call")
        if not c.user_id:
            stats["unattributed"] += 1
            bump(db, day, "no_user_id")
    db.commit()
    return stats


def ingest_otlp(db: sqlite3.Connection, prices: PriceBook, body: dict) -> dict:
    calls, rejected = parse(body)
    stats = store_calls(db, prices, calls)
    if rejected:
        bump(db, datetime.now(timezone.utc).date().isoformat(), "rejected_span", len(rejected))
        db.commit()
    return {**stats, "rejected": len(rejected), "rejections": rejected[:5]}


def store_api_usage(db: sqlite3.Connection, prices: PriceBook, rows: list[dict]) -> int:
    n = 0
    for r in rows:
        cur = db.execute("INSERT OR IGNORE INTO api_usage (id, ts, day, user_id, unit, quantity, task_id, cost_pico) VALUES (?,?,?,?,?,?,?,?)",
                         (r["id"], r["ts"], r["ts"][:10], r.get("user_id"), r["unit"], int(r["quantity"]), r.get("task_id"),
                          prices.api_cost_pico(r["unit"], int(r["quantity"]))))
        n += cur.rowcount
    db.commit()
    return n
