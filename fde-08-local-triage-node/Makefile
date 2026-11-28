# One command per step. `make help` lists them.
T ?= Hi, this is Maria Lopez. Card 4111 1111 1111 1111 was charged twice. Call me at (415) 555-0132.

.PHONY: help setup model test demo triage serve mock-cloud eval bench sizing gpu-up reset

help: ## Show this help
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  \033[36m%-10s\033[0m %s\n", $$1, $$2}'

setup: ## Install Python 3.12 + dependencies (needs uv)
	uv sync

model: ## Download the dev model for Ollama (qwen3:8b, ~5.2 GB) and the 4B comparison
	ollama pull qwen3:8b && ollama pull qwen3:4b

test: ## 21 tests, no model needed (~1 s)
	uv run pytest

demo: ## Five tickets through the real local model (needs `ollama serve`)
	uv run triage-node demo

triage: ## Triage one message: make triage T="..."
	uv run triage-node triage "$(T)"

serve: ## The node API on :8097
	uv run triage-node serve

mock-cloud: ## The fake cloud model on :8098
	uv run triage-node mock-cloud

eval: ## Quality on 168 labeled tickets, 8B vs 4B vs rules (~12 min)
	uv run python scripts/eval.py

bench: ## Cold start, prompt cache, concurrency, rules speed
	uv run python scripts/bench.py

sizing: ## Which GPUs fit an AWQ 8B, and how many tickets at once
	uv run python scripts/sizing.py

gpu-up: ## Production on an NVIDIA GPU: vLLM + AWQ + the node (see deploy/)
	docker compose -f deploy/docker-compose.gpu.yml up -d

reset: ## Delete local queue, audit log and results
	rm -rf data
