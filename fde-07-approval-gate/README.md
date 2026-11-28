# Project 7 · Async Temporal Approval Gate

An AI procurement agent wants to spend USD 50,000. This project makes it **wait for people**:
a durable [Temporal](https://temporal.io) workflow posts an approval request to Slack, waits
hours or days for signed button clicks, enforces the approval policy (limits, four eyes,
no self-approval), and only then creates the purchase order, **exactly once**, even if the
worker or the Temporal server crash in the middle.

```
agent ──POST──► gateway ──start──► Temporal ◄──poll── worker ──► Slack: [Approve] [Reject]
                   ▲                  ▲                    └────► procurement API (Idempotency-Key)
Slack click ──signed──┘──── signal ───┘   (stored durably, even with no worker running)
```

## Quick start

```bash
brew install uv temporal        # Linux: see https://docs.temporal.io/cli
make setup
make test      # 17 tests, ~8 s, on Temporal's time-skipping test server
make demo      # the whole story in one process
make crash     # real processes, kill -9 the worker and the Temporal server
```

## Measured (`make crash`, real processes, SQLite-backed dev server)

| What | Result |
|---|---|
| Click while **no worker** is running | accepted in ~8 ms, stored as a signal |
| Worker **and** Temporal server killed (-9), both restarted | fresh worker finished the approval in ~1.5 s; 1 PO |
| Worker killed after the PO was committed, before it learned the number | retried after the 30 s activity timeout with the same key → same PO; 1 PO |
| 48 h expiry in tests (time skipping) | ~2.5 s |

## Run the pieces yourself

```bash
make temporal                  # terminal 1 (UI: http://localhost:8233)
make mocks                     # terminal 2
make gateway                   # terminal 3
make worker                    # terminal 4 (start two; kill one)
make submit && make status     # terminal 5
```

Real Slack: create an app with the `chat:write` scope, enable Interactivity with the
Request URL `https://<your-host>/slack/interactions`, and set `SLACK_API_URL=https://slack.com/api`,
`SLACK_BOT_TOKEN`, `SLACK_SIGNING_SECRET` (see `.env.example`).

The full walkthrough lives at FDE Academy, Project 7.
