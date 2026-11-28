"""Does the estimator tell the truth? Run the simulated company many times, with different
random seeds, and compare each method with the known true time saved.

A good 95% interval should contain the truth in about 95% of runs. A good point estimate
should be right on average (bias near 0%).

    uv run python scripts/prove.py            # 30 runs, ~3 minutes
    RUNS=10 uv run python scripts/prove.py
"""

from __future__ import annotations

import json
import os
import statistics
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from finops_roi.simulate import run  # noqa: E402
from finops_roi.store import connect  # noqa: E402
from finops_roi.value import estimate  # noqa: E402

RUNS = int(os.environ.get("RUNS", "30"))
OUT = Path(__file__).resolve().parents[1] / "data" / "prove.json"


def main() -> None:
    rows = []
    with tempfile.TemporaryDirectory() as tmp:
        for seed in range(1, RUNS + 1):
            db_path = Path(tmp) / f"s{seed}.db"
            truth = run(db_path, seed=seed)["truth"]
            db = connect(db_path)
            for dept, t in truth.items():
                e = estimate(db, dept, boot=200, seed=seed)
                rows.append({"seed": seed, "dept": dept, "truth": t["hours_saved"], "did": e.hours_saved, "lo": e.hours_ci[0], "hi": e.hours_ci[1],
                             "naive": e.naive_hours, "vendor": e.vendor_hours})
            db.close()
            db_path.unlink()
            print(f"  run {seed}/{RUNS}", flush=True)

    def bias(key):
        return statistics.fmean((r[key] - r["truth"]) / r["truth"] for r in rows if r["truth"] > 0)

    coverage = statistics.fmean(r["lo"] <= r["truth"] <= r["hi"] for r in rows)
    by_dept = {}
    for d in sorted({r["dept"] for r in rows}):
        rs = [r for r in rows if r["dept"] == d]
        by_dept[d] = {"coverage": statistics.fmean(r["lo"] <= r["truth"] <= r["hi"] for r in rs),
                      "did_bias": statistics.fmean((r["did"] - r["truth"]) / r["truth"] for r in rs),
                      "naive_bias": statistics.fmean((r["naive"] - r["truth"]) / r["truth"] for r in rs),
                      "vendor_bias": statistics.fmean((r["vendor"] - r["truth"]) / r["truth"] for r in rs)}
    report = {"runs": RUNS, "estimates": len(rows), "ci_coverage": coverage,
              "mean_bias": {"difference_in_differences": bias("did"), "before_after": bias("naive"), "vendor_15_min_per_use": bias("vendor")},
              "by_department": by_dept}
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(report, indent=2))
    print(f"\n{RUNS} simulated companies × 6 departments = {len(rows)} estimates")
    print(f"95% interval contains the true hours saved: {coverage:.0%} of the time")
    print(f"mean error  DiD {bias('did'):+.1%} · before/after {bias('naive'):+.1%} · vendor claim {bias('vendor'):+.1%}\n")
    print(f"{'department':<22}{'coverage':>9}{'DiD':>9}{'before/after':>14}{'vendor':>9}")
    for d, v in by_dept.items():
        print(f"{d:<22}{v['coverage']:>9.0%}{v['did_bias']:>+9.1%}{v['naive_bias']:>+14.1%}{v['vendor_bias']:>+9.0%}")


if __name__ == "__main__":
    main()
