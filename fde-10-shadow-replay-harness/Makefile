# One command per step. `make help` lists them.
OLLAMA_URL ?= http://127.0.0.1:11434
export OLLAMA_URL

.PHONY: help setup test generate replay-v1 replay-v2 compare judge leak report all reset

help: ## Show this help
	@grep -E '^[a-z0-9-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  \033[36m%-10s\033[0m %s\n", $$1, $$2}'

setup: ## Install Python 3.12 + dependencies (needs uv); `ollama pull qwen3:8b` for the replays
	uv sync

test: ## 14 tests with a scripted agent, no model needed (~1 s)
	uv run pytest

generate: ## Create the 500-ticket Brightline history (data/history.jsonl, data/kb.json)
	uv run shadow-replay generate

replay-v1: ## Replay all 500 tickets through prompt v1 (real model; ~20 min with 4 parallel slots)
	uv run shadow-replay replay --agent v1

replay-v2: ## Replay all 500 tickets through prompt v2
	uv run shadow-replay replay --agent v2

compare: ## Paired comparison v1 → v2 (McNemar)
	uv run shadow-replay compare v1 v2

judge: ## Grade v2's replies, and calibrate the grader with seeded defects
	uv run shadow-replay judge v2

leak: ## EXPERIMENT: replay 100 tickets with the answer leaked in, to measure the inflation
	uv run shadow-replay replay --agent v2 --leak --limit 100

report: ## Write data/report-v2.html
	uv run shadow-replay report v2

all: generate replay-v1 replay-v2 compare judge leak report ## Everything, in order

reset: ## Delete generated data and the cache
	rm -rf data
