import math

from conftest import tiny_company
from finops_roi.attribution import UNATTRIBUTED, monthly_costs
from finops_roi.money import PICO
from finops_roi.roi import build, teams
from finops_roi.value import estimate


def test_costs_follow_people_when_they_move(db, prices):
    db.executemany("INSERT INTO directory VALUES (?,?,?,?,?)", [
        ("u1", "Support A", "Support", "2026-01-01", "2026-03-01"),
        ("u1", "Legal A", "Legal", "2026-03-01", "9999-12-31")])
    for sid, day in (("s1", "2026-02-10"), ("s2", "2026-03-10"), ("s3", "2026-03-11")):
        db.execute("INSERT INTO events (span_id, ts, day, user_id, model, input_tokens, output_tokens, cost_pico, received_at) VALUES (?,?,?,?,?,?,?,?,?)",
                   (sid, day, day, "u1" if sid != "s3" else None, "frontier-small", 1, 1, PICO, day))
    c = monthly_costs(db, prices)
    assert c["2026-02"]["Support"]["llm"] == PICO          # charged to the team they were in THEN
    assert c["2026-03"]["Legal"]["llm"] == PICO
    assert c["2026-03"][UNATTRIBUTED]["llm"] == PICO        # no user id: visible, not hidden


def test_estimator_recovers_a_known_effect_despite_a_trend(db):
    tiny_company(db, effect=0.20, trend=0.03)
    e = estimate(db, "Ops", boot=50)
    assert abs(e.pct_change - (-0.20)) < 1e-9               # exact: no noise in this data
    assert e.naive_pct < -0.25                               # before/after also credits the trend to the AI
    assert e.vendor_hours > e.hours_saved


def test_no_effect_means_no_savings(db):
    tiny_company(db, effect=0.0, trend=0.03)
    e = estimate(db, "Ops", boot=50)
    assert abs(e.pct_change) < 1e-9 and abs(e.hours_saved) < 1e-6
    assert e.naive_hours > 0                                 # the naive method would still claim savings


def test_report_adds_up_to_the_cent(db, prices):
    tiny_company(db)
    for i in range(7):
        db.execute("INSERT INTO events (span_id, ts, day, user_id, model, input_tokens, output_tokens, cost_pico, received_at) VALUES (?,?,?,?,?,?,?,?,?)",
                   (f"e{i}", "2026-02-10", "2026-02-10", "C0" if i % 3 else None, "frontier-small", 1, 1, PICO // 3 + i, "x"))
    r = build(db, prices, boot=30)
    parts = sum(d["cost_cents"] for d in r["departments"]) + r["totals"]["unattributed_cents"]
    assert parts == r["totals"]["cost_cents"]
    ops = r["departments"][0]
    assert ops["cost_split"]["seats"] > 0                    # licences count from the rollout date
    assert ops["cost_split"]["platform"] == 0                # the platform fee only starts in March
    assert math.isclose(ops["pct_change"], -0.20, abs_tol=1e-9)


def test_small_teams_are_merged(db, prices):
    tiny_company(db)                                         # every team has 2 people
    db.execute("INSERT INTO events (span_id, ts, day, user_id, model, input_tokens, output_tokens, cost_pico, received_at) VALUES ('x','2026-02-10','2026-02-10','C0','frontier-small',1,1,1,'x')")
    t = teams(db, k=5)
    assert [x["team"] for x in t] == ["Other teams (< 5 people)"] and t[0]["merged"]
