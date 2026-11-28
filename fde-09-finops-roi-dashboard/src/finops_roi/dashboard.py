"""The dashboard: one self-contained HTML page (no JavaScript framework, no CDN), so it can
be emailed, printed to PDF for a QBR, or opened on a locked-down customer laptop.

It leads with what an executive sponsor asks ("is it worth it, per department?"), then
shows the evidence a finance analyst checks (reconciliation, data quality, method).
"""

from __future__ import annotations

from html import escape

CSS = """
:root{--ink:#1d1b18;--muted:#6f685f;--line:#ddd2c3;--paper:#f7f2ea;--card:#fffdf9;--good:#3f8f4e;--bad:#c4552c;--warn:#b98a1c;
--cost:#c9b6ea;--value:#95c072;--ci:#3b362f}
*{box-sizing:border-box}body{margin:0;font:15px/1.5 ui-sans-serif,system-ui,-apple-system,Segoe UI,sans-serif;background:var(--paper);color:var(--ink)}
.wrap{max-width:1180px;margin:0 auto;padding:24px 16px 60px}h1{font-size:26px;margin:0}h2{font-size:18px;margin:34px 0 10px}
.sub{color:var(--muted);margin:4px 0 0}.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:12px;margin-top:18px}
.kpi,.card{background:var(--card);border:1.5px solid var(--line);border-radius:14px;padding:14px 16px}
.kpi b{display:block;font-size:24px;font-family:ui-monospace,Menlo,monospace}.kpi span{color:var(--muted);font-size:12.5px;text-transform:uppercase;letter-spacing:.05em}
.kpi small{color:var(--muted)}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(340px,1fr));gap:12px}
.badge{display:inline-block;font-size:11.5px;font-weight:700;padding:2px 9px;border-radius:999px;border:1.5px solid currentColor}
.good{color:var(--good)}.bad{color:var(--bad)}.warn{color:var(--warn)}
table{width:100%;border-collapse:collapse;background:var(--card);border:1.5px solid var(--line);border-radius:12px;overflow:hidden;font-size:14px}
th,td{padding:8px 10px;border-bottom:1px solid var(--line);text-align:right}th:first-child,td:first-child{text-align:left}
th{font-size:12px;text-transform:uppercase;letter-spacing:.04em;color:var(--muted);background:#faf5ee}
.note{color:var(--muted);font-size:13px}.row{display:flex;justify-content:space-between;gap:10px;align-items:baseline}
svg text{font:11px ui-sans-serif,system-ui,sans-serif;fill:var(--muted)}
@media print{body{background:#fff}.card,.kpi,table{break-inside:avoid}}
"""


def money(x: float) -> str:
    return f"${x:,.0f}" if abs(x) >= 100 else f"${x:,.2f}"


def pct(x: float | None) -> str:
    return "—" if x is None else f"{x * 100:+.0f}%"


def verdict(d: dict) -> tuple[str, str]:
    lo, hi = d["roi_ci"] if d["roi_ci"] else (None, None)
    if lo is not None and lo > 0:
        return "good", "Pays for itself"
    if hi is not None and hi < 0:
        return "bad", "Costs more than it saves"
    return "warn", "Not proven yet"


def bar(cost: float, value: float, lo: float, hi: float, scale: float, w: int = 300) -> str:
    """Cost vs measured value, with the 95% interval as a whisker."""
    sx = lambda v: 8 + v / scale * (w - 16)  # noqa: E731
    return f"""<svg viewBox="0 0 {w} 56" width="100%" role="img" aria-label="cost {money(cost)}, value {money(value)}">
<rect x="8" y="6" width="{max(1, sx(cost) - 8):.1f}" height="16" rx="4" fill="var(--cost)"/>
<rect x="8" y="30" width="{max(1, sx(value) - 8):.1f}" height="16" rx="4" fill="var(--value)"/>
<line x1="{sx(lo):.1f}" x2="{sx(hi):.1f}" y1="38" y2="38" stroke="var(--ci)" stroke-width="1.6"/>
<line x1="{sx(lo):.1f}" x2="{sx(lo):.1f}" y1="33" y2="43" stroke="var(--ci)" stroke-width="1.6"/>
<line x1="{sx(hi):.1f}" x2="{sx(hi):.1f}" y1="33" y2="43" stroke="var(--ci)" stroke-width="1.6"/>
</svg>"""


def trend(monthly: list[dict], w: int = 1100, h: int = 220) -> str:
    top = max(max(m["value"], m["cost"]) for m in monthly) * 1.1 or 1
    bw = (w - 60) / len(monthly)
    out = [f'<svg viewBox="0 0 {w} {h + 30}" width="100%" role="img" aria-label="monthly cost and value">']
    for i in range(5):
        y = 10 + (h - 10) * i / 4
        out.append(f'<line x1="50" x2="{w}" y1="{y:.0f}" y2="{y:.0f}" stroke="var(--line)"/><text x="44" y="{y + 4:.0f}" text-anchor="end">{money(top * (1 - i / 4))}</text>')
    for i, m in enumerate(monthly):
        x = 60 + i * bw
        for j, (k, col) in enumerate((("cost", "var(--cost)"), ("value", "var(--value)"))):
            bh = (h - 10) * m[k] / top
            out.append(f'<rect x="{x + j * bw * 0.36 + bw * 0.12:.1f}" y="{h - bh:.1f}" width="{bw * 0.34:.1f}" height="{bh:.1f}" rx="4" fill="{col}"><title>{m["month"]} {k}: {money(m[k])}</title></rect>')
        out.append(f'<text x="{x + bw / 2:.0f}" y="{h + 18}" text-anchor="middle">{m["month"]}</text>')
    out.append("</svg>")
    return "".join(out)


def render(r: dict, customer: str = "Northwind Mutual") -> str:
    t = r["totals"]
    ds = sorted(r["departments"], key=lambda d: -(d["value"] - d["cost_cents"] / 100))
    scale = max(max(d["value_ci"][1], d["cost_cents"] / 100) for d in ds)
    cards = []
    for d in ds:
        cls, text = verdict(d)
        cost = d["cost_cents"] / 100
        cards.append(f"""<div class="card"><div class="row"><b>{escape(d["department"])}</b><span class="badge {cls}">{text}</span></div>
{bar(cost, d["value"], *d["value_ci"], scale=scale)}
<div class="row note"><span>■ cost {money(cost)}</span><span>■ value {money(d["value"])} <span class="mono">[{money(d["value_ci"][0])}–{money(d["value_ci"][1])}]</span></span></div>
<p style="margin:8px 0 0"><b>{escape(d["kpi_name"])}</b>: {d["kpi_actual"]:.1f} min per {escape(d["kpi_unit"])}, vs {d["kpi_counterfactual"]:.1f} min without the tool
(<b>{d["pct_change"] * 100:+.1f}%</b>, 95% CI {d["pct_ci"][0] * 100:+.1f}% to {d["pct_ci"][1] * 100:+.1f}%)</p>
<p class="note" style="margin:4px 0 0">{d["hours_saved"]:,.0f} hours saved · ≈{d["fte_freed_last_month"]:.1f} FTE freed last month · ROI {pct(d["roi"])} [{pct(d["roi_ci"][0])}, {pct(d["roi_ci"][1])}] · {d["treated_teams"]} teams with the tool vs {d["control_teams"]} without</p></div>""")

    methods = "".join(f"""<tr><td>{escape(d["department"])}</td><td>{d["vendor_hours"]:,.0f}</td><td>{d["naive_hours"]:,.0f}</td>
<td><b>{d["hours_saved"]:,.0f}</b> <span class="note mono">[{d["hours_ci"][0]:,.0f}–{d["hours_ci"][1]:,.0f}]</span></td></tr>""" for d in ds)
    recon = "".join(f"""<tr><td>{escape(x["provider"])} · {x["month"]}</td><td>{money(x["invoice_cents"] / 100)}</td><td>{money(x["computed_cents"] / 100)}</td>
<td class="{'good' if abs(x["variance_pct"]) < 0.01 or abs(x["invoice_cents"] - x["computed_cents"]) < 100 else 'bad'}">{x["variance_pct"] * 100:+.2f}%</td>
<td class="note">{money(x["todays_price_cents"] / 100)} ({x["todays_price_variance_pct"] * 100:+.1f}%)</td></tr>""" for x in r["reconciliation"])
    q = r["quality"]
    split_rows = "".join(f"""<tr><td>{escape(d["department"])}</td>{''.join(f'<td>{money(d["cost_split"][k])}</td>' for k in ("llm", "api", "shared", "seats", "platform"))}<td><b>{money(d["cost_cents"] / 100)}</b></td></tr>""" for d in ds)
    team_rows = "".join(f"""<tr><td>{escape(x["team"])}{' <span class="note">(merged)</span>' if x["merged"] else ''}</td><td>{x["people"]}</td><td>{x["ai_tasks"]:,}</td><td>{money(x["cost"])}</td></tr>""" for x in r["teams"])

    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>AI ROI · {escape(customer)}</title><style>{CSS}</style></head><body><div class="wrap">
<h1>AI value report · {escape(customer)}</h1>
<p class="sub">{r["months"][0]} to {r["months"][-1]} · every cost attributed to a department · time saved measured in your own systems, against teams without the tool</p>
<div class="kpis">
<div class="kpi"><span>Total AI cost</span><b>{money(t["cost_cents"] / 100)}</b><small>tokens, APIs, infrastructure, licences, platform</small></div>
<div class="kpi"><span>Measured value</span><b>{money(t["value"])}</b><small>95% CI {money(t["value_ci"][0])} – {money(t["value_ci"][1])}</small></div>
<div class="kpi"><span>Return on investment</span><b class="{'good' if t['roi_ci'][0] > 0 else 'warn'}">{pct(t["roi"])}</b><small>95% CI {pct(t["roi_ci"][0])} to {pct(t["roi_ci"][1])}</small></div>
<div class="kpi"><span>Hours given back</span><b>{t["hours_saved"]:,.0f}</b><small>≈ {t["hours_saved"] / 140:,.1f} person-months</small></div>
</div>

<h2>By department</h2><div class="grid">{''.join(cards)}</div>

<h2>Cost and value per month</h2><div class="card">{trend(r["monthly"])}<p class="note">■ purple: cost · ■ green: measured value. Rollout started in March; January–February are the baseline.</p></div>

<h2>Three ways to count hours saved</h2>
<table><tr><th>Department</th><th>Vendor claim<br>(15 min per AI use)</th><th>Before / after<br>(rollout teams only)</th><th>Difference-in-differences<br>(vs teams without the tool)</th></tr>{methods}</table>
<p class="note">Only the last column subtracts what would have happened anyway (everyone got faster this half-year; Claims and Finance had seasonal peaks). It's the one this report uses.</p>

<h2>Where the money goes</h2>
<table><tr><th>Department</th><th>LLM tokens</th><th>Metered APIs</th><th>Shared infra</th><th>Licences</th><th>Platform</th><th>Total</th></tr>{split_rows}
<tr><td>Unattributed</td><td colspan="5" class="note">calls with no user id (batch jobs, misconfigured clients)</td><td>{money(t["unattributed_cents"] / 100)}</td></tr></table>

<h2>Does it match the invoice?</h2>
<table><tr><th>Provider · month</th><th>Invoice</th><th>Our computed cost</th><th>Variance</th><th>If priced at today's rates</th></tr>{recon}</table>
<p class="note">A small negative variance is telemetry we never received (retries that gave up, crashed clients). Pricing every call at today's rate instead of the rate on the day would be off by several percent before the May price change.</p>

<h2>Data quality</h2>
<div class="kpis">
<div class="kpi"><span>LLM calls ingested</span><b>{q["llm_calls"]:,}</b></div>
<div class="kpi"><span>Duplicates dropped</span><b>{q["duplicates_dropped"]:,}</b><small>retried exports, same span id</small></div>
<div class="kpi"><span>Calls without a user</span><b>{q["spans_without_user"]:,}</b><small>{q["unattributed_cost_share"]:.1%} of LLM spend</small></div>
<div class="kpi"><span>Tasks from your systems</span><b>{q["tasks"]:,}</b><small>{q["tasks_linked_to_ai_calls"]:,} linked to AI calls</small></div>
</div>

<h2>Teams</h2>
<table><tr><th>Team</th><th>People</th><th>AI-assisted tasks</th><th>LLM cost</th></tr>{team_rows}</table>
<p class="note">Teams with fewer than 5 people are merged so no small group can be singled out. Nothing in this report is per person.</p>

<h2>Method</h2><div class="card note">
<p><b>Cost</b> is computed from OpenTelemetry GenAI spans, priced at the rate in force on the day of each call, in exact integer pico-dollars, rounded once with the largest-remainder method so departments add up to the total. Shared infrastructure is split by usage, the platform fee by seat-days.</p>
<p><b>Time saved</b> comes from task handle times in your own systems. For each department we fit team and week effects on all work done without the tool, predict how long the rollout teams' work would have taken, and compare with what it took (an intent-to-treat effect over all their tasks). The 95% interval comes from resampling whole teams.</p>
<p><b>Value</b> = hours saved × the loaded hourly rate your finance team provided. Hours saved are capacity, not cash, until someone decides what to do with them.</p></div>
</div></body></html>"""
