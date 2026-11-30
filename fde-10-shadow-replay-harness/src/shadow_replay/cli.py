"""shadow-replay <command>. `shadow-replay -h` lists them."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA = Path(os.environ.get("DATA_DIR", ROOT / "data"))


def load_scores(path: Path):
    from .data import Action
    from .score import TicketScore
    out = []
    for line in path.read_text().splitlines():
        s = json.loads(line)["score"]
        s["proposed"], s["expected"] = Action(**s["proposed"]), Action(**s["expected"])
        out.append(TicketScore(**s))
    return out


def print_summary(name: str, summary: dict) -> None:
    o = summary["overall"]
    print(f"\n{name}: {o['passed']}/{o['n']} unique tickets fully correct = {o['rate']:.1%} (95% CI {o['ci'][0]:.1%}–{o['ci'][1]:.1%}),"
          f" {o['critical']} with a critical violation · human: {o['human_correct']}/{o['n']} correct, {o['human_critical']} critical")
    print(f"{'category':<21}{'n':>4}{'correct':>9}{'95% CI':>15}{'critical':>9}{'human':>7}  gate")
    for c, b in summary["categories"].items():
        print(f"{c:<21}{b['n']:>4}{b['rate']:>9.0%}{f'{b[chr(99) + chr(105)][0]:.0%}–{b[chr(99) + chr(105)][1]:.0%}':>15}{b['critical']:>9}{b['human_correct'] / b['n']:>7.0%}  {b['gate']}")


def main() -> None:
    ap = argparse.ArgumentParser(prog="shadow-replay", description="Replay historical tickets through an agent in shadow mode.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("generate", help="create the 500-ticket Brightline history")
    r = sub.add_parser("replay", help="replay every ticket through an agent version")
    r.add_argument("--agent", default="v2")
    r.add_argument("--model", default=os.environ.get("MODEL", "qwen3:8b"))
    r.add_argument("--url", default=os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434"))
    r.add_argument("--concurrency", type=int, default=int(os.environ.get("CONCURRENCY", "4")))
    r.add_argument("--limit", type=int, default=0)
    r.add_argument("--leak", action="store_true", help="EXPERIMENT: let the agent see the future (to measure the inflation)")
    s = sub.add_parser("summary", help="print the gates for a replay")
    s.add_argument("run", default="v2", nargs="?")
    c = sub.add_parser("compare", help="paired comparison of two replays (McNemar)")
    c.add_argument("a")
    c.add_argument("b")
    j = sub.add_parser("judge", help="grade the replay's replies, and calibrate the grader with seeded defects")
    j.add_argument("run", default="v2", nargs="?")
    j.add_argument("--url", default=os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434"))
    j.add_argument("--model", default=os.environ.get("JUDGE_MODEL", "qwen3:8b"))
    rep = sub.add_parser("report", help="write the HTML report")
    rep.add_argument("run", default="v2", nargs="?")
    rep.add_argument("--baseline", default="v1")
    a = ap.parse_args()

    if a.cmd == "generate":
        from .generate import write
        print(write(DATA))
    elif a.cmd == "replay":
        from .agent import OllamaAgent
        from .cache import Cache
        from .generate import load
        from .replay import run
        from .score import summarize
        records, kb = load(DATA)
        if a.limit:
            records = records[: a.limit]
        name = a.agent + ("-leak" if a.leak else "")
        cache = Cache(DATA / "cache.db")
        asyncio.run(run(OllamaAgent(a.agent, a.model, a.url), records, kb, DATA / f"replay-{name}.jsonl", cache, a.concurrency, leak=a.leak))
        print(f"cache: {cache.hits} hits, {cache.misses} model calls")
        print_summary(name, summarize(load_scores(DATA / f"replay-{name}.jsonl")))
    elif a.cmd == "summary":
        from .score import summarize
        print_summary(a.run, summarize(load_scores(DATA / f"replay-{a.run}.jsonl")))
    elif a.cmd == "compare":
        from .score import mcnemar
        m = mcnemar(load_scores(DATA / f"replay-{a.a}.jsonl"), load_scores(DATA / f"replay-{a.b}.jsonl"))
        print(f"{m['tickets']} tickets · {a.a} {m['first_rate']:.1%} → {a.b} {m['second_rate']:.1%}")
        print(f"only {a.a} right: {m['only_first_right']} · only {a.b} right: {m['only_second_right']} · McNemar exact p = {m['p_value']:.2g}")
    elif a.cmd == "judge":
        from .generate import load
        from .judge import Judge, calibration, grade_all, seeded
        records, kb = load(DATA)
        kb_by_id = {x.id: x for x in kb}
        rows = [json.loads(line) for line in (DATA / f"replay-{a.run}.jsonl").read_text().splitlines()]
        items = [{"ticket": r["ticket"], "ticket_text": r["clean_text"], "reply": r["raw"]["reply"], "language": r["language"],
                  "kb_text": "\n".join(f"[{k}] {kb_by_id[k].title}: {kb_by_id[k].body}" for k in r["kb"]),
                  "passed": r["score"]["correct"] and not r["score"]["violations"]}
                 for r in rows if r.get("raw") and r["raw"].get("reply") and r["score"]["category"] != "spam" and not r["score"]["duplicate"]]
        judge = Judge(a.model, a.url)
        graded = asyncio.run(grade_all(judge, items))
        ok = [g["grade"] for g in graded if g["grade"]]
        means = {d: sum(g[d] for g in ok) / len(ok) for d in ("resolves", "accurate", "tone", "language")}
        pool = [i for i in items if i["passed"] and i["language"] == "en"]
        cal = calibration(asyncio.run(grade_all(judge, seeded(pool))))
        out = {"run": a.run, "judge": f"{a.model}", "graded": len(ok), "means": means, "calibration": cal,
               "grades": [{"ticket": g["ticket"], **(g["grade"] or {})} for g in graded]}
        (DATA / "judge.json").write_text(json.dumps(out, indent=2, ensure_ascii=False))
        print(json.dumps({k: v for k, v in out.items() if k != "grades"}, indent=2))
    elif a.cmd == "report":
        from .report import write_report
        print(write_report(DATA, a.run, a.baseline))


if __name__ == "__main__":
    main()
