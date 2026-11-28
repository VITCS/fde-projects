"""One SQLite file. Three kinds of data, from three different owners:

  telemetry   events, api_usage          ← our AI application (OpenTelemetry)
  customer    tasks, directory, rollouts ← the customer's own systems (ticketing, HR, IT)
  finance     invoices                   ← the provider's bill

Value is measured from the CUSTOMER's data, not from our telemetry: "the AI was called"
proves nothing; "tickets got resolved faster than they would have" does.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (           -- one LLM call (an OpenTelemetry GenAI span)
  span_id TEXT PRIMARY KEY,                   -- dedupe key: retried exports don't double-count
  trace_id TEXT, ts TEXT NOT NULL, day TEXT NOT NULL,
  user_id TEXT, model TEXT NOT NULL, provider TEXT, operation TEXT,
  input_tokens INTEGER NOT NULL, output_tokens INTEGER NOT NULL,
  cached_tokens INTEGER NOT NULL DEFAULT 0, cache_write_tokens INTEGER NOT NULL DEFAULT 0,
  batch INTEGER NOT NULL DEFAULT 0, workflow TEXT, task_id TEXT,
  cost_pico INTEGER NOT NULL, received_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_day ON events(day);
CREATE TABLE IF NOT EXISTS api_usage (        -- metered non-LLM APIs (OCR pages, search queries)
  id TEXT PRIMARY KEY, ts TEXT NOT NULL, day TEXT NOT NULL, user_id TEXT,
  unit TEXT NOT NULL, quantity INTEGER NOT NULL, task_id TEXT, cost_pico INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (            -- the customer's unit of work (ticket, claim, contract)
  task_id TEXT PRIMARY KEY, user_id TEXT NOT NULL, day TEXT NOT NULL,
  minutes REAL NOT NULL,                      -- handle time from THEIR system
  ai_used INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS tasks_day ON tasks(day);
CREATE TABLE IF NOT EXISTS directory (        -- who was in which team WHEN (people move)
  user_id TEXT NOT NULL, team TEXT NOT NULL, department TEXT NOT NULL,
  valid_from TEXT NOT NULL, valid_to TEXT NOT NULL DEFAULT '9999-12-31',
  PRIMARY KEY (user_id, valid_from)
);
CREATE TABLE IF NOT EXISTS departments (
  department TEXT PRIMARY KEY, hourly_rate_usd TEXT NOT NULL,   -- loaded cost per hour, from THEIR finance team
  kpi_unit TEXT NOT NULL, kpi_name TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS rollouts (         -- when each team got the AI tool
  team TEXT PRIMARY KEY, department TEXT NOT NULL, adopted_on TEXT   -- NULL = not (yet) rolled out
);
CREATE TABLE IF NOT EXISTS invoices (
  provider TEXT NOT NULL, month TEXT NOT NULL, amount_cents INTEGER NOT NULL,
  PRIMARY KEY (provider, month)
);
CREATE TABLE IF NOT EXISTS ingest_log (       -- data quality, shown on the dashboard
  day TEXT NOT NULL, kind TEXT NOT NULL, n INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (day, kind)
);
"""


def connect(path: Path | str) -> sqlite3.Connection:
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, check_same_thread=False)
    db.row_factory = sqlite3.Row
    db.executescript("PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON;" + SCHEMA)
    return db


def bump(db: sqlite3.Connection, day: str, kind: str, n: int = 1) -> None:
    db.execute("INSERT INTO ingest_log (day, kind, n) VALUES (?, ?, ?) ON CONFLICT (day, kind) DO UPDATE SET n = n + excluded.n", (day, kind, n))
