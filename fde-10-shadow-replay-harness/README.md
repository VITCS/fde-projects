# Project 10 · Historical Shadow Replay Harness

"92% on a public benchmark" doesn't tell a support lead whether the agent would have
handled *their* tickets. This harness replays 500 historical tickets (messy: forwarded
threads, four languages, phone transcripts, mistyped order numbers, duplicates) through
the agent **in shadow mode**: its refunds, cancellations and escalations are recorded,
never executed. Each ticket sees the account and help centre **as they were that day**.
Decisions are scored against the support **policy** (not just the human, who was wrong
sometimes), and every category gets a launch gate: GO, ASSIST or HOLD.

## Quick start

```bash
make setup && ollama pull qwen3:8b
make test        # 14 tests with a scripted agent, no model needed
make generate    # 500 tickets, 15 help-centre articles
make all         # replay v1 and v2, compare, judge, leak experiment, report (~1 h with 4 parallel slots)
open data/report-v2.html    # sample: docs/sample-report.html
```

## Measured (qwen3:8b via Ollama, 484 unique tickets)

| | v1 prompt | v2 prompt | human agents |
|---|---|---|---|
| Fully correct (action + no critical violation + language) | 68.4% | **74.2%** (95% CI 70.1–77.9%) | 97.5% |
| Tickets with a critical violation | 123 | 84 | 13 |

* v1 → v2 on the same tickets: 33 fixed, 5 broken, McNemar p = 4.3 × 10⁻⁶.
* **GO** for account access, order status, privacy requests and product questions (41% of volume); **ASSIST** for legal threats; **HOLD** for everything that moves money.
* Leakage: showing the agent the resolving human's note lifted the same 99 tickets from 81% to 95%.
* The reply judge caught 92–100% of seeded defects (false policy, non-answers, rudeness, wrong language), with 5 false alarms in 60 sound replies.
* The agent was right where the human broke policy on 6 tickets.

## On a real customer

Use `src/shadow_replay/importers/zendesk.py` with their export, account snapshots and
outcomes; encode their policy in `policy.py`; point `agent.py` at the real agent (anything
with an async `complete(prompt)`), and run `make all`.

The full walkthrough lives at FDE Academy, Project 10.
