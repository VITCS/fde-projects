# One command per step. `make help` lists them.
.PHONY: help setup test simulate report serve prove reset

help: ## Show this help
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  \033[36m%-9s\033[0m %s\n", $$1, $$2}'

setup: ## Install Python 3.12 + dependencies (needs uv)
	uv sync

test: ## 13 tests (~1 s)
	uv run pytest

simulate: ## Generate Northwind Mutual: 178 people, 234k tasks, 109k LLM calls, known true effects (~3 s)
	uv run finops-roi simulate

report: ## Print the ROI report per department
	uv run finops-roi report

serve: ## Dashboard + OTLP ingest on http://127.0.0.1:8099
	uv run finops-roi serve

prove: ## 30 simulated companies: does the 95% interval contain the truth? (~3 min)
	uv run python scripts/prove.py

reset: ## Delete generated data
	rm -rf data
