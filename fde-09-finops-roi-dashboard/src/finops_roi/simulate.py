"""A synthetic customer, with a KNOWN answer, so we can check the pipeline gets it right.

"Northwind Mutual", an insurer: six departments, 35 teams, ~170 people, Jan-Jun 2026. Two
months of baseline, then the AI tool rolls out team by team (two waves; two teams per
department are held back as controls). Everything a real deployment throws at you is in here:

  * a company-wide trend: everyone gets ~0.8% faster per week (new hires ramping up, a
    January backlog clearing). Before/after comparisons credit this to the AI.
  * a seasonal shock in some departments (storm season for Claims, quarter-end for Finance)
  * adoption ramps up: the tool is used on 35% of tasks in week 1, 85% by week 6
  * a different TRUE effect per department, including one (Engineering) that's ~zero
  * people moving teams mid-period, spans without a user id, retried (duplicate) spans,
    a little lost telemetry, a mid-May price cut, batch jobs, OCR and search API usage

The true time saved is recorded per task (`truth.json`), and never read by the estimator.
"""

from __future__ import annotations

import json
import math
import random
import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from .ingest import store_api_usage, store_calls
from .otlp import LLMCall
from .pricing import PriceBook
from .store import connect

START, END = date(2026, 1, 5), date(2026, 6, 30)
WAVES = [date(2026, 3, 2), date(2026, 4, 13)]


@dataclass
class Dept:
    key: str
    name: str
    rate: str            # loaded USD/hour, from the customer's finance team
    unit: str
    kpi: str
    median_min: float
    per_day: float       # tasks per person per day
    effect: float        # TRUE reduction in handle time when the AI is used on a task
    shock: float         # seasonal slowdown in weeks 10-14
    calls: list          # (model, input, output, cached, cache_write, batch_share) per AI-assisted task
    api: list            # (unit, quantity) per AI-assisted task
    teams: int


DEPTS = [
    Dept("support", "Customer Support", "48.00", "ticket", "Average handle time", 14, 24, 0.24, 0.00,
         [("frontier-small", 2200, 380, 1500, 0, 0.0), ("embed-small", 300, 0, 0, 0, 0.0)], [], 8),
    Dept("claims", "Claims", "62.00", "claim", "Claim processing time", 38, 8, 0.18, 0.15,
         [("frontier-large", 9500, 850, 4000, 0, 0.3)], [("ocr.page", 6)], 6),
    Dept("underwriting", "Underwriting", "85.00", "submission", "Submission review time", 55, 5, 0.12, 0.00,
         [("frontier-large", 12500, 950, 6000, 0, 0.0)], [("search.query", 3)], 5),
    Dept("legal", "Legal", "140.00", "contract", "First-pass contract review", 95, 2.5, 0.30, 0.00,
         [("frontier-large", 48000, 2600, 30000, 0, 0.0), ("embed-small", 600, 0, 0, 0, 0.0)], [], 5),
    Dept("finance", "Finance Operations", "70.00", "invoice exception", "Exception handling time", 22, 13, 0.15, 0.12,
         [("local-8b", 3200, 320, 0, 0, 0.0)], [], 6),
    Dept("engineering", "Engineering", "110.00", "pull request", "Review time per PR", 35, 4, 0.03, 0.00,
         [("frontier-large", 16000, 1300, 8000, 0, 0.0)], [], 5),
]


def weekdays():
    d = START
    while d <= END:
        if d.weekday() < 5:
            yield d
        d += timedelta(days=1)


def run(db_path: Path, scale: float = 1.0, seed: int = 42, prices_path: Path | None = None, out_dir: Path | None = None) -> dict:
    rnd = random.Random(seed)
    root = Path(__file__).resolve().parents[2]
    prices = PriceBook(prices_path or root / "config" / "prices.json")
    if db_path.exists():
        db_path.unlink()
    db = connect(db_path)

    users: list[tuple[str, Dept, str]] = []   # (user, dept, team at start)
    team_adopt: dict[str, date | None] = {}
    team_speed: dict[str, float] = {}
    for d in DEPTS:
        db.execute("INSERT INTO departments VALUES (?,?,?,?)", (d.name, d.rate, d.unit, d.kpi))
        # Two teams per department are held back as controls; the rest roll out in two waves.
        waves = [None, None] + [WAVES[i % 2] for i in range(d.teams - 2)]
        rnd.shuffle(waves)
        for t in range(d.teams):
            team = f"{d.name} · Team {chr(65 + t)}"
            team_adopt[team] = waves[t]
            team_speed[team] = math.exp(rnd.gauss(0, 0.12))              # some teams are just faster
            db.execute("INSERT INTO rollouts VALUES (?,?,?)", (team, d.name, waves[t].isoformat() if waves[t] else None))
            size = max(3, round(rnd.choice([3, 4, 5, 6, 7]) * scale))
            for _ in range(size):
                users.append((f"u{len(users) + 1:04d}", d, team))

    # People who move team mid-period (SCD type 2 directory).
    moves = {}
    for u, d, team in rnd.sample(users, 6):
        others = [t for t in team_adopt if t.startswith(d.name) and t != team]
        moves[u] = (date(2026, rnd.choice([3, 4, 5]), 1), rnd.choice(others))
    for u, d, team in users:
        if u in moves:
            when, new = moves[u]
            db.execute("INSERT INTO directory VALUES (?,?,?,?,?)", (u, team, d.name, START.isoformat(), when.isoformat()))
            db.execute("INSERT INTO directory VALUES (?,?,?,?,?)", (u, new, d.name, when.isoformat(), "9999-12-31"))
        else:
            db.execute("INSERT INTO directory VALUES (?,?,?,?,?)", (u, team, d.name, START.isoformat(), "9999-12-31"))

    truth: dict[str, dict] = {d.name: {"true_effect_when_used": d.effect, "hours_saved": 0.0, "treated_tasks": 0, "ai_tasks": 0} for d in DEPTS}
    calls: list[LLMCall] = []
    api_rows: list[dict] = []
    task_rows = []
    invoice: dict[tuple[str, str], int] = {}
    lost = dupes = 0
    for day in weekdays():
        week = (day - START).days // 7
        trend = math.exp(-0.008 * week)
        for u, d, team0 in users:
            team = moves[u][1] if u in moves and day >= moves[u][0] else team0
            adopted = team_adopt[team]
            shock = 1 + (d.shock if 9 <= week <= 13 else 0)
            for _ in range(_poisson(rnd, d.per_day)):
                base = d.median_min * team_speed[team] * trend * shock * math.exp(rnd.gauss(0, 0.45))
                used = False
                if adopted and day >= adopted:
                    wk = (day - adopted).days // 7
                    used = rnd.random() < min(0.85, 0.35 + 0.10 * wk)
                minutes = base * (1 - d.effect) if used else base
                tid = f"{d.key}-{uuid.UUID(int=rnd.getrandbits(128)).hex[:12]}"
                task_rows.append((tid, u, day.isoformat(), round(minutes, 3), int(used)))
                if adopted and day >= adopted:
                    truth[d.name]["treated_tasks"] += 1
                    truth[d.name]["hours_saved"] += (base - minutes) / 60
                if not used:
                    continue
                truth[d.name]["ai_tasks"] += 1
                ts = datetime.combine(day, time(9), tzinfo=timezone.utc) + timedelta(seconds=rnd.randrange(8 * 3600))
                for model, inp, out, cached, cw, batch_share in d.calls:
                    scale_tok = math.exp(rnd.gauss(0, 0.3))
                    c = LLMCall(span_id=uuid.UUID(int=rnd.getrandbits(128)).hex[:16], trace_id=uuid.UUID(int=rnd.getrandbits(128)).hex,
                                ts=ts, user_id=None if rnd.random() < 0.012 else u, model=model,
                                provider=prices.rate(model, day).provider, operation="embeddings" if model.startswith("embed") else "chat",
                                input_tokens=int((inp - cached) * scale_tok), output_tokens=int(out * scale_tok),
                                cached_tokens=int(cached * scale_tok), cache_write_tokens=cw, batch=rnd.random() < batch_share,
                                workflow=f"{d.key}.assist", task_id=tid)
                    cost = prices.llm_cost_pico(c.model, day, c.input_tokens, c.output_tokens, c.cached_tokens, c.cache_write_tokens, c.batch)
                    key = (c.provider or "", day.isoformat()[:7])
                    invoice[key] = invoice.get(key, 0) + cost                # the provider bills everything...
                    if rnd.random() < 0.003:
                        lost += 1                                             # ...but 0.3% of spans never reach us
                        continue
                    calls.append(c)
                    if rnd.random() < 0.02:
                        calls.append(c)                                       # exporter retry: same span twice
                        dupes += 1
                for unit, q in d.api:
                    api_rows.append({"id": uuid.UUID(int=rnd.getrandbits(128)).hex, "ts": ts.isoformat(), "user_id": u,
                                     "unit": unit, "quantity": q, "task_id": tid})

    db.executemany("INSERT INTO tasks VALUES (?,?,?,?,?)", task_rows)
    stats = store_calls(db, prices, calls)
    store_api_usage(db, prices, api_rows)
    for (provider, month), pico in invoice.items():
        if provider != "on-prem":
            db.execute("INSERT INTO invoices VALUES (?,?,?)", (provider, month, round(pico / 10**10)))
    db.commit()

    for v in truth.values():
        v["hours_saved"] = round(v["hours_saved"], 1)
    summary = {"seed": seed, "users": len(users), "tasks": len(task_rows), "llm_calls_sent": len(calls),
               "duplicates_sent": dupes, "spans_lost": lost, "ingest": stats, "truth": truth}
    if out_dir:
        (out_dir / "truth.json").write_text(json.dumps(summary, indent=2))
    db.close()
    return summary


def _poisson(rnd: random.Random, lam: float) -> int:
    # Knuth's method; fine for the small rates here.
    L, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rnd.random()
        if p <= L:
            return k
        k += 1
