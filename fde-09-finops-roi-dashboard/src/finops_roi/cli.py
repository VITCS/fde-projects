"""finops-roi <command>. `finops-roi -h` lists them."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import uvicorn

from .config import Settings


def _report(s: Settings) -> None:
    from .pricing import PriceBook
    from .roi import build
    from .store import connect

    r = build(connect(s.db_path), PriceBook(s.prices_path), boot=s.bootstrap)
    t = r["totals"]
    print(f"\n{s.customer} · {r['months'][0]} to {r['months'][-1]}")
    print(f"total cost ${t['cost_cents'] / 100:,.2f} · measured value ${t['value']:,.0f} (95% CI ${t['value_ci'][0]:,.0f}–${t['value_ci'][1]:,.0f})"
          f" · ROI {t['roi'] * 100:+.0f}% [{t['roi_ci'][0] * 100:+.0f}%, {t['roi_ci'][1] * 100:+.0f}%]\n")
    print(f"{'department':<20}{'cost':>11}{'value':>11}{'ROI':>8}{'95% CI':>17}{'handle time':>14}  verdict")
    for d in sorted(r["departments"], key=lambda d: -d["roi"]):
        lo, hi = d["roi_ci"]
        v = "pays for itself" if lo > 0 else "costs more than it saves" if hi < 0 else "not proven"
        print(f"{d['department']:<20}{d['cost_cents'] / 100:>11,.0f}{d['value']:>11,.0f}{d['roi'] * 100:>+7.0f}%{f'[{lo * 100:+.0f}%, {hi * 100:+.0f}%]':>17}{d['pct_change'] * 100:>+13.1f}%  {v}")
    print(f"\nunattributed cost ${t['unattributed_cents'] / 100:,.2f} · reconciliation:")
    for x in r["reconciliation"]:
        if x["provider"] == "provider-a":
            print(f"  {x['month']}  invoice ${x['invoice_cents'] / 100:,.2f}  ours ${x['computed_cents'] / 100:,.2f}  ({x['variance_pct'] * 100:+.2f}%)"
                  f"   at today's prices: {x['todays_price_variance_pct'] * 100:+.1f}%")


def main() -> None:
    ap = argparse.ArgumentParser(prog="finops-roi", description="Department-level AI cost attribution and measured ROI.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sim = sub.add_parser("simulate", help="generate the Northwind Mutual dataset (with known true effects)")
    sim.add_argument("--seed", type=int, default=42)
    sub.add_parser("report", help="print the ROI report")
    sv = sub.add_parser("serve", help="run the API + dashboard (default :8099)")
    sv.add_argument("--port", type=int, default=8099)
    a = ap.parse_args()
    s = Settings()
    if a.cmd == "simulate":
        from .simulate import run
        out = run(s.db_path, seed=a.seed, out_dir=s.db_path.parent)
        print(json.dumps({k: v for k, v in out.items() if k != "truth"}, indent=2))
        print("true hours saved:", {k: v["hours_saved"] for k, v in out["truth"].items()})
    elif a.cmd == "report":
        _report(s)
    elif a.cmd == "serve":
        from .server import create_app
        print(f"dashboard on http://127.0.0.1:{a.port}")
        uvicorn.run(create_app(s), host="127.0.0.1", port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
