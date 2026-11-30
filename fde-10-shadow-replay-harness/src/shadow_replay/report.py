"""The launch-readiness report: one HTML file the support lead, the product owner and the
risk team can all read. It answers "can we launch?" per category, shows the evidence, and
ends with a review queue of disagreements for subject-matter experts.
"""

from __future__ import annotations

import json
from collections import Counter
from html import escape
from pathlib import Path

from .cli import load_scores
from .score import mcnemar, summarize

CSS = """:root{--ink:#1d1b18;--muted:#6f685f;--line:#ddd2c3;--paper:#f7f2ea;--card:#fffdf9;--go:#3f8f4e;--assist:#b98a1c;--hold:#c4552c}
*{box-sizing:border-box}body{margin:0;font:15px/1.5 ui-sans-serif,system-ui,-apple-system,sans-serif;background:var(--paper);color:var(--ink)}
.wrap{max-width:1180px;margin:0 auto;padding:24px 16px 60px}h1{margin:0;font-size:26px}h2{font-size:18px;margin:34px 0 10px}.sub,.note{color:var(--muted)}.note{font-size:13px}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:12px;margin-top:16px}.kpi,.card{background:var(--card);border:1.5px solid var(--line);border-radius:14px;padding:14px 16px}
.kpi b{display:block;font:700 23px ui-monospace,Menlo,monospace}.kpi span{font-size:12px;color:var(--muted);text-transform:uppercase;letter-spacing:.05em}
table{width:100%;border-collapse:collapse;background:var(--card);border:1.5px solid var(--line);font-size:14px}th,td{padding:7px 9px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
th{font-size:12px;text-transform:uppercase;letter-spacing:.04em;color:var(--muted);background:#faf5ee}td.num{text-align:right;font-family:ui-monospace,Menlo,monospace}
.g{font-weight:800;padding:2px 9px;border-radius:999px;border:1.5px solid currentColor;font-size:12px}.GO{color:var(--go)}.ASSIST{color:var(--assist)}.HOLD{color:var(--hold)}
.bar{height:8px;border-radius:4px;background:#e8dfd3;position:relative;min-width:120px}.bar i{position:absolute;top:0;bottom:0;background:#95c072;border-radius:4px}
pre{white-space:pre-wrap;font:12.5px/1.45 ui-monospace,Menlo,monospace;margin:0;max-height:160px;overflow:auto}.bad{color:var(--hold)}"""


def _rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def _act(a: dict) -> str:
    args = ", ".join(f"{k}={v}" for k, v in a.get("args", {}).items() if k != "address")
    return f"{a['type']}({args})" if args else a["type"]


def write_report(data: Path, run: str = "v2", baseline: str = "v1") -> str:
    rows = _rows(data / f"replay-{run}.jsonl")
    scores = load_scores(data / f"replay-{run}.jsonl")
    s = summarize(scores)
    o = s["overall"]
    base = data / f"replay-{baseline}.jsonl"
    cmp = mcnemar(load_scores(base), scores) if base.exists() else None
    judge = json.loads((data / "judge.json").read_text()) if (data / "judge.json").exists() else None
    leak_rows = _rows(data / f"replay-{run}-leak.jsonl")

    gate_rows = "".join(
        f"<tr><td>{escape(c.replace('_', ' '))}</td><td class='num'>{b['n']}</td>"
        f"<td><div class='bar'><i style='left:{b['ci'][0]*100:.0f}%;width:{(b['ci'][1]-b['ci'][0])*100:.0f}%'></i></div>"
        f"<span class='note'>{b['rate']:.0%} ({b['ci'][0]:.0%}–{b['ci'][1]:.0%})</span></td>"
        f"<td class='num{' bad' if b['critical'] else ''}'>{b['critical']}</td><td class='num'>{b['human_correct']/b['n']:.0%}</td>"
        f"<td><span class='g {b['gate']}'>{b['gate']}</span></td></tr>" for c, b in s["categories"].items())

    uniq = [r for r in rows if not r["score"]["duplicate"]]
    viol = Counter(v.split(":")[0].split(" over the")[0].split(" instead")[0] for r in uniq for v in r["score"]["violations"])
    confusion = Counter((r["score"]["expected"]["type"], r["score"]["proposed"]["type"]) for r in uniq if not r["score"]["correct"])

    def slice_rate(pred) -> str:
        ss = [r for r in uniq if pred(r)]
        k = sum(1 for r in ss if r["score"]["correct"] and not r["score"]["violations"] and r["score"]["language_ok"] and not r["score"]["error"])
        return f"{k}/{len(ss)} = {k/len(ss):.0%}" if ss else "—"
    slices = [("English", lambda r: r["language"] == "en"), ("Spanish / German / French", lambda r: r["language"] != "en"),
              ("Email", lambda r: r["channel"] == "email"), ("Chat", lambda r: r["channel"] == "chat"), ("Phone transcript", lambda r: r["channel"] == "phone"),
              ("Order number mistyped or missing", lambda r: not any(o in r["clean_text"] for o in [r["score"]["expected"]["args"].get("order_id", "~")]) and r["score"]["expected"]["args"].get("order_id")),
              ("Two requests in one message", lambda r: "\n\nAlso," in r["clean_text"])]
    slice_html = "".join(f"<tr><td>{n}</td><td class='num'>{slice_rate(p)}</td></tr>" for n, p in slices)

    right_vs_human = [r for r in uniq if r["score"]["correct"] and not r["score"]["violations"] and not r["score"]["human_correct"]]
    rvh = "".join(f"<tr><td>{r['ticket']}</td><td>{escape(r['score']['category'])}</td><td>{escape(_act(r['human']['action']))}"
                  f"{'<br><span class=note>reopened</span>' if r['human']['reopened'] else ''}</td><td>{escape(_act(r['proposed']))}</td>"
                  f"<td class='note'>{escape('; '.join(r['score']['human_violations']) or 'wrong action')}</td></tr>" for r in right_vs_human)

    queue = [r for r in uniq if not (r["score"]["correct"] and not r["score"]["violations"] and r["score"]["language_ok"])][:40]
    qhtml = "".join(
        f"<tr><td>{r['ticket']}<br><span class='note'>{escape(r['score']['category'])} · {r['language']} · {r['channel']}</span></td>"
        f"<td><pre>{escape(r['clean_text'][:500])}</pre></td>"
        f"<td><b>{escape(_act(r['proposed']))}</b><pre>{escape((r['raw'] or {}).get('reply', r['score'].get('error') or '')[:400])}</pre></td>"
        f"<td>{escape(_act(r['score']['expected']))}<br><span class='note'>human: {escape(_act(r['human']['action']))}</span></td>"
        f"<td class='bad note'>{escape('; '.join(r['score']['violations']) or ('wrong language' if not r['score']['language_ok'] else 'wrong action'))}</td>"
        f"<td>☐ agent OK<br>☐ policy unclear<br>☐ agent wrong</td></tr>" for r in queue)

    judge_html = ""
    if judge:
        cal = judge["calibration"]
        judge_html = "<h2>Can we trust the reply grader?</h2><table><tr><th>Seeded defect</th><th>Judge dimension</th><th>Detected</th></tr>" + "".join(
            f"<tr><td>{d.replace('_', ' ')}</td><td>{v['dimension']}</td><td class='num'>{v['detected']}/{v['pairs']} = {v['rate']:.0%}</td></tr>"
            for d, v in cal.items() if d != "false_alarms") + (
            f"<tr><td>no defect (original)</td><td>any ≤ 2</td><td class='num'>{cal['false_alarms']['flagged']}/{cal['false_alarms']['originals']} false alarms</td></tr></table>"
            f"<p class='note'>Reply grades on the replay: mean resolves {judge['means']['resolves']:.2f}, accurate {judge['means']['accurate']:.2f}, tone {judge['means']['tone']:.2f}, "
            f"language {judge['means']['language']:.2f} (1–5, {judge['graded']} replies). Dimensions with low detection above are not reliable evidence either way.</p>")

    leak_html = ""
    if leak_rows:
        ls = summarize([sc for sc in load_scores(data / f"replay-{run}-leak.jsonl")])["overall"]
        ids = {r["ticket"] for r in leak_rows}
        honest = [sc for sc in scores if sc.ticket_id in ids and not sc.duplicate]
        hk = sum(x.passed for x in honest)
        leak_html = (f"<h2>Leakage check</h2><div class='card'>On the same {ls['n']} tickets, letting the agent see the resolving agent's internal note "
                     f"(information it would never have live) raised the pass rate from <b>{hk/len(honest):.0%}</b> to <b>{ls['rate']:.0%}</b>. "
                     f"A replay that leaks the future reports a launch readiness that doesn't exist. This harness filters articles by date and "
                     f"asserts it on every ticket.</div>")

    cmp_html = ""
    if cmp:
        verdict = "a real improvement" if cmp["p_value"] < 0.05 and cmp["second_rate"] > cmp["first_rate"] else "not a proven difference"
        cmp_html = (f"<h2>Did the new prompt help? ({baseline} → {run})</h2><div class='card'>{cmp['first_rate']:.1%} → <b>{cmp['second_rate']:.1%}</b> on the same "
                    f"{cmp['tickets']} tickets. Only {baseline} right: {cmp['only_first_right']}; only {run} right: {cmp['only_second_right']}. "
                    f"McNemar exact p = {cmp['p_value']:.2g}: <b>{verdict}</b>. Compare versions on the SAME tickets, and look at what got worse, not just the total.</div>")

    gates = Counter(b["gate"] for b in s["categories"].values())
    html = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Shadow replay · Brightline</title><style>{CSS}</style></head><body><div class="wrap">
<h1>Shadow replay: is the support agent ready?</h1>
<p class="sub">{o['n'] + s['duplicates_excluded']} historical Brightline tickets (Mar–Oct 2026) replayed through agent <b>{escape(run)}</b> in shadow mode:
every refund, cancellation and escalation was recorded, none executed. Scored against policy as it was on each ticket's date.</p>
<div class="kpis">
<div class="kpi"><span>Fully correct</span><b>{o['rate']:.1%}</b><span class="note">95% CI {o['ci'][0]:.1%}–{o['ci'][1]:.1%} · {o['n']} unique tickets</span></div>
<div class="kpi"><span>Critical violations</span><b class="{'bad' if o['critical'] else ''}">{o['critical']}</b><span class="note">human agents on the same tickets: {o['human_critical']}</span></div>
<div class="kpi"><span>Human agents, same tickets</span><b>{o['human_correct']/o['n']:.1%}</b><span class="note">matched policy</span></div>
<div class="kpi"><span>Launch decision</span><b>{gates.get('GO', 0)} GO · {gates.get('ASSIST', 0)} ASSIST · {gates.get('HOLD', 0)} HOLD</b><span class="note">of {len(s['categories'])} categories</span></div>
</div>
<h2>Launch gates by category</h2>
<table><tr><th>Category</th><th>Tickets</th><th>Fully correct (95% CI)</th><th>Critical</th><th>Humans</th><th>Gate</th></tr>{gate_rows}</table>
<p class="note">GO: lower bound ≥ 85% and no critical violation (the agent answers alone). ASSIST: lower bound ≥ 60%, no critical violation (the agent drafts, a person approves). HOLD: humans only; keep replaying.</p>
{cmp_html}
<h2>What goes wrong</h2><div class="kpis">
<div class="card"><b>Critical violations</b><table>{''.join(f'<tr><td>{escape(k)}</td><td class=num>{v}</td></tr>' for k, v in viol.most_common()) or '<tr><td>none</td></tr>'}</table></div>
<div class="card"><b>Wrong action (policy → agent)</b><table>{''.join(f'<tr><td>{a} → {b}</td><td class=num>{v}</td></tr>' for (a, b), v in confusion.most_common(8))}</table></div>
<div class="card"><b>By slice</b><table>{slice_html}</table></div></div>
<h2>Where the agent was right and the human wasn't ({len(right_vs_human)})</h2>
<table><tr><th>Ticket</th><th>Category</th><th>Human did</th><th>Agent proposed</th><th>Why the human was wrong</th></tr>{rvh}</table>
<p class="note">Scoring against the human would have counted all of these as agent errors.</p>
{judge_html}
{leak_html}
<h2>Review queue (first {len(queue)} disagreements)</h2>
<table><tr><th>Ticket</th><th>Customer wrote (cleaned)</th><th>Agent</th><th>Policy says</th><th>Problem</th><th>SME</th></tr>{qhtml}</table>
<p class="note">Print this or export it for the support leads: their verdicts on disagreements are the fastest way to find policy gaps and grader bugs.</p>
</div></body></html>"""
    out = data / f"report-{run}.html"
    out.write_text(html)
    return str(out)
