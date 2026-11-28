"""Who spent it. Every cost lands on a department, or visibly on "Unattributed".

People move between teams. A cost is charged to the team the person was in ON THE DAY of
the call (a slowly-changing dimension, "type 2": each directory row has valid_from/valid_to),
not to their team today. Otherwise moving one heavy user rewrites last quarter's numbers.

Licences are per person, pro-rated by the days their team had the tool. The platform fee
(vendor contract, internal run cost) is shared by those seat-days. Leaving these out is
how dashboards end up claiming 30,000% ROI: tokens are the cheap part.

Shared costs with no per-call price (a GPU node for the local model, a vector database)
are split by each department's share of the usage that drives them, with exact integer
allocation so the parts add up to the bill.
"""

from __future__ import annotations

import calendar
import sqlite3
from collections import defaultdict
from datetime import date, timedelta

from .money import allocate
from .pricing import PriceBook

UNATTRIBUTED = "Unattributed"

_JOIN = """LEFT JOIN directory d ON d.user_id = {t}.user_id AND {t}.day >= d.valid_from AND {t}.day < d.valid_to"""


def monthly_costs(db: sqlite3.Connection, prices: PriceBook) -> dict[str, dict[str, dict[str, int]]]:
    """{month: {department: {"llm": pico, "api": pico, "shared": pico}}}"""
    out: dict[str, dict[str, dict[str, int]]] = defaultdict(lambda: defaultdict(lambda: {"llm": 0, "api": 0, "shared": 0, "seats": 0, "platform": 0}))
    for r in db.execute(f"SELECT substr(e.day,1,7) m, COALESCE(d.department, ?) dept, SUM(e.cost_pico) c FROM events e {_JOIN.format(t='e')} GROUP BY m, dept", (UNATTRIBUTED,)):
        out[r["m"]][r["dept"]]["llm"] += r["c"]
    for r in db.execute(f"SELECT substr(a.day,1,7) m, COALESCE(d.department, ?) dept, SUM(a.cost_pico) c FROM api_usage a {_JOIN.format(t='a')} GROUP BY m, dept", (UNATTRIBUTED,)):
        out[r["m"]][r["dept"]]["api"] += r["c"]
    # Shared monthly costs, split by the usage that drives them.
    for name, (pico, driver) in prices.shared.items():
        model = driver.split()[0]
        usage: dict[str, dict[str, int]] = defaultdict(dict)
        for r in db.execute(f"""SELECT substr(e.day,1,7) m, COALESCE(d.department, ?) dept, SUM(e.input_tokens + e.output_tokens + e.cached_tokens) t
                                FROM events e {_JOIN.format(t='e')} WHERE e.model = ? GROUP BY m, dept""", (UNATTRIBUTED, model)):
            usage[r["m"]][r["dept"]] = r["t"]
        for m, weights in usage.items():
            for dept, share in allocate(pico, weights).items():
                out[m][dept]["shared"] += share
    # Seats: days each person's team had the tool, per month.
    seat_days: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    span = db.execute("SELECT MIN(day) a, MAX(day) b FROM tasks").fetchone()
    last = date.fromisoformat(span["b"]) if span["b"] else date.today()
    for r in db.execute("""SELECT d.department, d.valid_from, d.valid_to, r.adopted_on FROM directory d
                           JOIN rollouts r ON r.team = d.team WHERE r.adopted_on IS NOT NULL"""):
        start = max(date.fromisoformat(r["valid_from"]), date.fromisoformat(r["adopted_on"]))
        end = min(date.fromisoformat(r["valid_to"]) if r["valid_to"] < "9999" else last + timedelta(days=1), last + timedelta(days=1))
        d = start
        while d < end:
            seat_days[d.isoformat()[:7]][r["department"]] += 1
            d += timedelta(days=1)
    for m, by_dept in seat_days.items():
        y, mo = int(m[:4]), int(m[5:])
        dim = calendar.monthrange(y, mo)[1]
        for dept, days in by_dept.items():
            out[m][dept]["seats"] += prices.seat_month * days // dim
        if date(y, mo, dim) >= prices.platform_from:
            for dept, share in allocate(prices.platform_month, dict(by_dept)).items():
                out[m][dept]["platform"] += share
    return {m: dict(v) for m, v in sorted(out.items())}


def unattributed_share(db: sqlite3.Connection) -> float:
    r = db.execute(f"SELECT SUM(CASE WHEN d.department IS NULL THEN e.cost_pico ELSE 0 END) u, SUM(e.cost_pico) t FROM events e {_JOIN.format(t='e')}").fetchone()
    return (r["u"] or 0) / r["t"] if r["t"] else 0.0
