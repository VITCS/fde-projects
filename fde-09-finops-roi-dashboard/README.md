# Project 9 · Department-Level FinOps & ROI Dashboard

Enterprise AI contracts get cancelled when nobody can answer "what are we getting for
this?" in the customer's own terms. This pipeline answers it per department:

* **exact cost**: OpenTelemetry GenAI spans priced at the rate in force on the day of each
  call (integer pico-dollars), plus metered APIs, shared GPU/vector-DB costs split by usage,
  licences and the platform fee, reconciled against the provider's invoice;
* **measured time saved**: handle times from the customer's own systems, compared against
  teams that didn't have the tool yet (difference-in-differences), with a 95% interval;
* **ROI in their units**: "first-pass contract review 94.7 → 74.6 min", hours given back,
  value at their loaded hourly rate, and an honest verdict per department.

## Quick start

```bash
make setup
make test        # 13 tests
make simulate    # Northwind Mutual: 6 departments, 35 teams, 178 people, 234k tasks, 109k LLM calls
make report      # the numbers
make serve       # dashboard on http://127.0.0.1:8099 (sample: docs/sample-report.html)
make prove       # 30 simulated companies with known answers (~3 min)
```

## Measured

| | |
|---|---|
| 95% interval contains the true hours saved | **95%** of 180 estimates (30 companies × 6 departments) |
| Mean error, difference-in-differences | **−1.9%** |
| Mean error, before/after | +153% |
| Mean error, "15 minutes per AI use" | +386% |
| Computed spend vs invoice | −0.09% to −0.32% (telemetry we never received) |
| Same, priced at today's rate instead of the day's | up to −7.7% |
| Departments + unattributed vs total | equal to the cent |

Sample result (Northwind Mutual, Jan–Jun 2026): $75,185 total cost, $367,294 measured value
(95% CI $262k–$477k), ROI +389%. Legal +1,326%; Engineering −22% (interval −131% to +90%):
**not proven**, and the dashboard says so.

## Plugging into a real customer

* Point the apps' OTLP exporter (or an OpenTelemetry Collector, see `deploy/otel-collector.yaml`)
  at `POST /v1/traces` with `user.id` and `app.task.id` on every GenAI span.
* Feed the customer's tasks (ticket/claim/contract id, person, day, handle time) to `POST /v1/tasks`,
  their directory history to the `directory` table and the rollout dates to `rollouts`.
* Put your contract's rates, licences and platform fee in `config/prices.json`, and agree
  the loaded hourly rate per department with their finance team.
* Hold back at least two teams per department as controls during rollout. Without them,
  there is nothing to compare against.

The full walkthrough lives at FDE Academy, Project 9.
