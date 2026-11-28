# Project 8 · Local Quantized Triage Node

When the data is too hot to move, bring the model to the data. A 4-bit quantized 8B model
on a single customer-owned GPU screens every support ticket for personal data and triages
it **offline**. Then a deterministic policy routes it: to the cloud as written, to the
cloud redacted, or **never out at all**.

```
helpdesk ─► node ─► rules (Luhn, mod-97, SSN ranges…)  ~20 µs
              │  └► local 8B model (JSON schema, thinking off)  ~2.6 s on a laptop
              ├─ public        → cloud
              ├─ confidential  → [NAME_1] … [CARD_1] → egress guard → cloud → reply restored locally
              └─ restricted    → local queue (health, legal, credentials, minors)
```

## Quick start

```bash
brew install uv ollama && ollama serve &
make setup model     # qwen3:8b (~5.2 GB) + qwen3:4b
make test            # 21 tests, no model needed
make demo            # five tickets through the real local model
make eval            # 168 labeled tickets: rules vs 8B vs 4B (~12 min)
make bench           # cold start, prompt, concurrency
make sizing          # which GPUs fit AWQ 8B, how many tickets at once
```

## Measured (168 labeled tickets, Apple M3 Max, Ollama Q4_K_M)

| Setup | Tickets that leaked PII (of 126) | Restricted that escaped | Kept local needlessly | Model p50 |
|---|---|---|---|---|
| rules only | 112 | 49 | 0 | – |
| rules + qwen3:4b | 5 | 0 | 18 | 2.0 s |
| **rules + qwen3:8b** | **0** | **0** | 18 | 2.6 s |

Throughput: 0.36 tickets/s with Ollama's default single slot, 0.87 with `OLLAMA_NUM_PARALLEL=4`.

## Production

`deploy/docker-compose.gpu.yml` serves `Qwen/Qwen3-8B-AWQ` with vLLM (`awq_marlin`, prefix
caching, fp8 KV) on one NVIDIA GPU, on an internal-only network, fully offline. It was
validated with `docker compose config` but not run here (no NVIDIA GPU): run `make eval`
and `make bench` against it on the customer's card before go-live.

The full walkthrough lives at FDE Academy, Project 8.
