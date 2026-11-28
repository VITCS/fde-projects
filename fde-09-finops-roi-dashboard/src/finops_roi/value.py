"""How much time did the AI actually save? Measured in the customer's own data.

The question is counterfactual: how long would these tickets have taken WITHOUT the tool?
Three ways to answer, from worst to best:

  1. "Vendor claim":   every AI call saves 15 minutes. Unfalsifiable, and usually huge.
  2. Before/after:     teams got faster after rollout. But everyone was getting faster
                       (new hires ramping up, a seasonal backlog clearing): that trend gets
                       credited to the AI.
  3. Difference-in-differences (what we use): compare teams that got the tool with teams
                       that hadn't yet, in the SAME weeks. Whatever hit everyone (seasons,
                       a reorg, a product launch) cancels out.

Implementation: the "imputation" estimator for staggered rollouts (Borusyak, Jaravel &
Spiess). Fit log(handle time) = team effect + week effect on every task done WITHOUT the
tool (control teams, and adopting teams before their rollout). Predict what treated
team-weeks would have looked like, and compare with what happened. The average gap is the
effect in log points; exp(gap) - 1 is the % change in handle time.

It's an intent-to-treat effect: averaged over ALL tasks of teams that have the tool,
whether or not the AI was used on that task. That's the honest number for a licence decision.

Uncertainty: tasks within a team are correlated, so we bootstrap whole TEAMS (resample
teams with replacement, refit, repeat), and because there are only a handful of teams per
department we widen the interval with a small-sample t correction. An interval that
includes zero means "not proven", and the dashboard says so.
"""

from __future__ import annotations

import math
import random
import sqlite3
import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date

VENDOR_MINUTES_PER_USE = 15.0     # the kind of number a vendor slide uses

# 97.5th percentile of Student's t by degrees of freedom (for 95% intervals with few teams).
T975 = {1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447, 7: 2.365, 8: 2.306, 9: 2.262, 10: 2.228,
        11: 2.201, 12: 2.179, 13: 2.160, 14: 2.145, 15: 2.131, 16: 2.120, 17: 2.110, 18: 2.101, 19: 2.093, 20: 2.086,
        25: 2.060, 30: 2.042}


@dataclass
class Cell:                        # one team-week, split by treated/untreated
    team: str
    week: int
    treated: bool
    n: int = 0
    sum_log: float = 0.0
    sum_minutes: float = 0.0
    ai_tasks: int = 0
    month_minutes: dict = field(default_factory=lambda: defaultdict(float))

    @property
    def mean_log(self) -> float:
        return self.sum_log / self.n


@dataclass
class Effect:
    department: str
    pct_change: float              # e.g. -0.18 = handle time 18% lower than it would have been
    pct_ci: tuple[float, float]
    hours_saved: float
    hours_ci: tuple[float, float]
    hours_by_month: dict[str, float]
    treated_tasks: int
    treated_teams: int
    control_teams: int
    skipped_cells: int
    naive_pct: float               # before/after, treated teams only
    naive_hours: float
    vendor_hours: float
    actual_minutes_treated: float

    @property
    def proven(self) -> bool:
        return self.hours_ci[0] > 0


def load_cells(db: sqlite3.Connection, department: str) -> dict[tuple[str, int, bool], Cell]:
    rows = db.execute("""
        SELECT t.day, t.minutes, t.ai_used, d.team, r.adopted_on
        FROM tasks t
        JOIN directory d ON d.user_id = t.user_id AND t.day >= d.valid_from AND t.day < d.valid_to
        LEFT JOIN rollouts r ON r.team = d.team
        WHERE d.department = ?""", (department,)).fetchall()
    if not rows:
        return {}
    start = min(date.fromisoformat(r["day"]) for r in rows).toordinal()
    cells: dict[tuple[str, int, bool], Cell] = {}
    for r in rows:
        week = (date.fromisoformat(r["day"]).toordinal() - start) // 7
        treated = r["adopted_on"] is not None and r["day"] >= r["adopted_on"]
        c = cells.setdefault((r["team"], week, treated), Cell(r["team"], week, treated))
        c.n += 1
        c.sum_log += math.log(r["minutes"])
        c.sum_minutes += r["minutes"]
        c.ai_tasks += r["ai_used"]
        c.month_minutes[r["day"][:7]] += r["minutes"]
    return cells


def _fit(untreated: list[Cell], iters: int = 60) -> tuple[dict[str, float], dict[int, float]]:
    """Two-way fixed effects by alternating projections (no matrix library needed)."""
    a: dict[str, float] = defaultdict(float)
    b: dict[int, float] = defaultdict(float)
    by_team, by_week = defaultdict(list), defaultdict(list)
    for c in untreated:
        by_team[c.team].append(c)
        by_week[c.week].append(c)
    for _ in range(iters):
        for t, cs in by_team.items():
            a[t] = sum(c.n * (c.mean_log - b[c.week]) for c in cs) / sum(c.n for c in cs)
        for w, cs in by_week.items():
            b[w] = sum(c.n * (c.mean_log - a[c.team]) for c in cs) / sum(c.n for c in cs)
    return dict(a), dict(b)


def _att(cells: list[Cell]) -> tuple[float, list[Cell], int]:
    """log(actual minutes / counterfactual minutes) over the treated team-weeks we can predict.

    The model is fitted on log minutes (handle times are skewed; effects are multiplicative),
    but hours saved are sums of plain minutes. exp(team + week) predicts the GEOMETRIC mean of
    a cell; the smearing factor (arithmetic / geometric mean within untreated cells) turns it
    into an arithmetic mean. Without it the estimate overstated savings by 3-5% (lesson #4)."""
    untreated = [c for c in cells if not c.treated]
    treated = [c for c in cells if c.treated]
    a, b = _fit(untreated)
    smear = sum(c.sum_minutes for c in untreated) / sum(c.n * math.exp(c.mean_log) for c in untreated)
    usable, skipped, actual, counterfactual = [], 0, 0.0, 0.0
    for c in treated:
        if c.team not in a or c.week not in b:
            skipped += 1             # no pre-period for the team, or no untreated team that week
            continue
        actual += c.sum_minutes
        counterfactual += c.n * math.exp(a[c.team] + b[c.week]) * smear
        usable.append(c)
    return (math.log(actual / counterfactual) if usable else 0.0), usable, skipped


def _hours(att: float, usable: list[Cell]) -> float:
    # counterfactual minutes = actual × exp(-att); saved = counterfactual - actual
    return sum(c.sum_minutes for c in usable) * (math.exp(-att) - 1) / 60


def estimate(db: sqlite3.Connection, department: str, boot: int = 400, seed: int = 9) -> Effect | None:
    cells_map = load_cells(db, department)
    if not cells_map:
        return None
    cells = list(cells_map.values())
    att, usable, skipped = _att(cells)
    hours = _hours(att, usable)
    by_month: dict[str, float] = defaultdict(float)
    for c in usable:
        for m, mins in c.month_minutes.items():
            by_month[m] += mins * (math.exp(-att) - 1) / 60

    # Cluster bootstrap over TEAMS (the unit the tool was rolled out to): resample teams with
    # replacement, refit, repeat. A replicate that happens to contain no team to compare
    # against for some treated weeks (no control, no not-yet-treated team) is redrawn.
    by_team = defaultdict(list)
    for c in cells:
        by_team[c.team].append(c)
    teams = sorted(by_team)
    rnd = random.Random(seed)
    atts = []
    tries = 0
    while len(atts) < boot and tries < boot * 5:
        tries += 1
        sample = []
        for k, t in enumerate(rnd.choices(teams, k=len(teams))):
            sample += [Cell(f"{t}#{k}", c.week, c.treated, c.n, c.sum_log, c.sum_minutes) for c in by_team[t]]
        a2, u2, skipped2 = _att(sample)
        if not u2 or skipped2 > 0.1 * (len(u2) + skipped2):
            continue
        atts.append(a2)
    # Few clusters (5-8 teams) make a plain percentile interval too narrow: it covered the
    # truth only 78% of the time in 180 simulated estimates. Small-sample correction instead:
    # bootstrap standard error × sqrt(G/(G-1)), and a t distribution with G-1 degrees of freedom.
    g = len(teams)
    se = statistics.stdev(atts) * math.sqrt(g / (g - 1)) if len(atts) > 2 else float("nan")
    half = T975.get(g - 1, 1.96) * se
    lo_att, hi_att = att - half, att + half

    # The two naive estimates, for comparison.
    treated_teams = {c.team for c in cells if c.treated}
    pre = [c for c in cells if c.team in treated_teams and not c.treated]
    post = [c for c in cells if c.treated]
    naive = (sum(c.sum_log for c in post) / sum(c.n for c in post)) - (sum(c.sum_log for c in pre) / sum(c.n for c in pre)) if pre and post else 0.0
    naive_hours = sum(c.sum_minutes for c in post) * (math.exp(-naive) - 1) / 60
    vendor_hours = sum(c.ai_tasks for c in cells) * VENDOR_MINUTES_PER_USE / 60

    return Effect(
        department=department, pct_change=math.exp(att) - 1,
        pct_ci=(math.exp(lo_att) - 1, math.exp(hi_att) - 1),
        # Uncertainty about the EFFECT, applied to the workload we actually observed.
        hours_saved=hours, hours_ci=(_hours(hi_att, usable), _hours(lo_att, usable)), hours_by_month=dict(sorted(by_month.items())),
        treated_tasks=sum(c.n for c in usable), treated_teams=len(treated_teams),
        control_teams=len({c.team for c in cells}) - len(treated_teams), skipped_cells=skipped,
        naive_pct=math.exp(naive) - 1, naive_hours=naive_hours, vendor_hours=vendor_hours,
        actual_minutes_treated=sum(c.sum_minutes for c in usable))
