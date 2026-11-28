"""The report: cost, measured value and ROI per department, in the customer's own units.

    value  = hours saved (difference-in-differences, with a 95% interval)
             × the department's loaded hourly rate (THEIR finance team's number)
    cost   = LLM tokens + metered APIs + an exact share of fixed infrastructure
    ROI    = value / cost − 1

Plus the two checks that make a CFO trust the rest:
    reconciliation  our computed spend vs the provider's invoice, per month
    data quality    duplicates dropped, spans without a user, telemetry coverage
and one that makes the works council trust it: no team smaller than K people is shown
on its own, and nothing is ever reported per person.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from decimal import Decimal

from .attribution import UNATTRIBUTED, monthly_costs, unattributed_share
from .money import PICO, PICO_PER_CENT, to_cents_exact, token_cost_pico
from .pricing import PriceBook
from .value import estimate

K_ANONYMITY = 5                 # smallest group shown on its own
HOURS_PER_FTE_MONTH = 140       # productive hours per person per month (set with the customer)


def _value_pico(hours: float, rate: str) -> int:
    return int(Decimal(str(round(hours, 4))) * Decimal(rate) * PICO)


def build(db: sqlite3.Connection, prices: PriceBook, boot: int = 400) -> dict:
    costs = monthly_costs(db, prices)
    depts = {r["department"]: dict(r) for r in db.execute("SELECT * FROM departments")}
    # Report every month with work in it, including the baseline months before any AI spend.
    months = sorted(set(costs) | {r["m"] for r in db.execute("SELECT DISTINCT substr(day,1,7) m FROM tasks")})
    costs = {m: costs.get(m, {}) for m in months}
    report: dict = {"months": months, "departments": [], "currency": "USD"}

    dept_cost_pico: dict[str, int] = defaultdict(int)
    for m in months:
        for d, c in costs[m].items():
            dept_cost_pico[d] += sum(c.values())
    cents = to_cents_exact(dept_cost_pico)       # the departments add up to the total, to the cent

    total_value = total_value_lo = total_value_hi = 0
    for name, meta in sorted(depts.items()):
        e = estimate(db, name, boot=boot)
        if e is None:
            continue
        cost = dept_cost_pico.get(name, 0)
        val, lo, hi = (_value_pico(h, meta["hourly_rate_usd"]) for h in (e.hours_saved, *e.hours_ci))
        total_value, total_value_lo, total_value_hi = total_value + val, total_value_lo + lo, total_value_hi + hi
        monthly = []
        cum, payback = 0, None
        for m in months:
            mc = sum(costs[m].get(name, {}).values())
            mv = _value_pico(e.hours_by_month.get(m, 0.0), meta["hourly_rate_usd"])
            cum += mv - mc
            if payback is None and mc and cum > 0:
                payback = m
            monthly.append({"month": m, "cost": mc / PICO, "value": mv / PICO})
        last = months[-1]
        actual_avg = e.actual_minutes_treated / max(1, e.treated_tasks)
        report["departments"].append({
            "department": name, "kpi_name": meta["kpi_name"], "kpi_unit": meta["kpi_unit"], "hourly_rate": float(meta["hourly_rate_usd"]),
            "cost_cents": cents.get(name, 0),
            "cost_split": {k: sum(costs[m].get(name, {}).get(k, 0) for m in months) / PICO for k in ("llm", "api", "shared", "seats", "platform")},
            "hours_saved": round(e.hours_saved, 1), "hours_ci": [round(x, 1) for x in e.hours_ci],
            "value": val / PICO, "value_ci": [lo / PICO, hi / PICO],
            "roi": (val / cost - 1) if cost else None, "roi_ci": [(lo / cost - 1), (hi / cost - 1)] if cost else None,
            "proven": e.proven,
            "pct_change": e.pct_change, "pct_ci": list(e.pct_ci),
            "kpi_actual": actual_avg, "kpi_counterfactual": actual_avg / (1 + e.pct_change),
            "fte_freed_last_month": e.hours_by_month.get(last, 0.0) / HOURS_PER_FTE_MONTH,
            "treated_tasks": e.treated_tasks, "treated_teams": e.treated_teams, "control_teams": e.control_teams,
            "naive_hours": round(e.naive_hours, 1), "vendor_hours": round(e.vendor_hours, 1),
            "payback_month": payback, "monthly": monthly,
        })

    total_cost = sum(dept_cost_pico.values())
    report["totals"] = {
        "cost_cents": sum(cents.values()), "unattributed_cents": cents.get(UNATTRIBUTED, 0),
        "value": total_value / PICO, "value_ci": [total_value_lo / PICO, total_value_hi / PICO],
        "roi": total_value / total_cost - 1 if total_cost else None,
        "roi_ci": [total_value_lo / total_cost - 1, total_value_hi / total_cost - 1] if total_cost else None,
        "hours_saved": sum(d["hours_saved"] for d in report["departments"]),
    }
    report["monthly"] = [{"month": m, "cost": sum(sum(c.values()) for c in costs[m].values()) / PICO,
                          "value": sum(next(x["value"] for x in d["monthly"] if x["month"] == m) for d in report["departments"])}
                         for m in months]
    report["reconciliation"] = reconcile(db, prices)
    report["quality"] = quality(db)
    report["teams"] = teams(db)
    return report


def reconcile(db: sqlite3.Connection, prices: PriceBook) -> list[dict]:
    """Our numbers vs the invoice. Plus what we'd get by (wrongly) pricing everything at
    today's rates: the classic mistake after a mid-month price change."""
    latest = max(r.effective for v in prices.rates.values() for r in v)
    rows = []
    for inv in db.execute("SELECT * FROM invoices ORDER BY provider, month"):
        ours = db.execute("SELECT COALESCE(SUM(cost_pico),0) c FROM events WHERE provider = ? AND substr(day,1,7) = ?", (inv["provider"], inv["month"])).fetchone()["c"]
        naive = 0
        for r in db.execute("""SELECT model, batch, SUM(input_tokens) i, SUM(output_tokens) o, SUM(cached_tokens) c, SUM(cache_write_tokens) w
                               FROM events WHERE provider = ? AND substr(day,1,7) = ? GROUP BY model, batch""", (inv["provider"], inv["month"])):
            rate = prices.rate(r["model"], latest)
            p = token_cost_pico(r["i"], rate.input) + token_cost_pico(r["o"], rate.output) + token_cost_pico(r["c"], rate.cached_input) + token_cost_pico(r["w"], rate.cache_write)
            naive += int(Decimal(p) * (1 - rate.batch_discount)) if r["batch"] else p
        ours_c, naive_c = round(ours / PICO_PER_CENT), round(naive / PICO_PER_CENT)
        rows.append({"provider": inv["provider"], "month": inv["month"], "invoice_cents": inv["amount_cents"], "computed_cents": ours_c,
                     "variance_pct": (ours_c - inv["amount_cents"]) / inv["amount_cents"] if inv["amount_cents"] else 0,
                     "todays_price_cents": naive_c,
                     "todays_price_variance_pct": (naive_c - inv["amount_cents"]) / inv["amount_cents"] if inv["amount_cents"] else 0})
    return rows


def quality(db: sqlite3.Connection) -> dict:
    log = {r["kind"]: r["n"] for r in db.execute("SELECT kind, SUM(n) n FROM ingest_log GROUP BY kind")}
    return {"llm_calls": log.get("llm_call", 0), "duplicates_dropped": log.get("duplicate_span", 0),
            "spans_without_user": log.get("no_user_id", 0), "rejected_spans": log.get("rejected_span", 0),
            "unpriced_calls": log.get("unpriced_model", 0), "unattributed_cost_share": unattributed_share(db),
            "tasks": db.execute("SELECT COUNT(*) n FROM tasks").fetchone()["n"],
            "tasks_linked_to_ai_calls": db.execute("SELECT COUNT(DISTINCT task_id) n FROM events WHERE task_id IS NOT NULL").fetchone()["n"]}


def teams(db: sqlite3.Connection, k: int = K_ANONYMITY) -> list[dict]:
    """Team-level spend and adoption. Teams with fewer than k people are merged per
    department, so no small group (or person) can be singled out."""
    sizes = {r["team"]: r["n"] for r in db.execute("SELECT team, COUNT(DISTINCT user_id) n FROM directory WHERE valid_to = '9999-12-31' GROUP BY team")}
    rows = db.execute("""
        SELECT d.department, d.team, SUM(e.cost_pico) cost, COUNT(DISTINCT e.task_id) ai_tasks
        FROM events e JOIN directory d ON d.user_id = e.user_id AND e.day >= d.valid_from AND e.day < d.valid_to
        GROUP BY d.department, d.team""").fetchall()
    merged: dict[tuple[str, str], dict] = {}
    for r in rows:
        small = sizes.get(r["team"], 0) < k
        key = (r["department"], f"Other teams (< {k} people)" if small else r["team"])
        m = merged.setdefault(key, {"department": key[0], "team": key[1], "people": 0, "cost": 0.0, "ai_tasks": 0, "merged": small})
        m["people"] += sizes.get(r["team"], 0)
        m["cost"] += r["cost"] / PICO
        m["ai_tasks"] += r["ai_tasks"]
    return sorted(merged.values(), key=lambda x: (x["department"], x["team"]))
