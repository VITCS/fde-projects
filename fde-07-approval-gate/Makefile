# One command per step. `make help` lists them.
.PHONY: help setup test demo crash temporal worker gateway mocks submit status reset

help: ## Show this help
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  \033[36m%-9s\033[0m %s\n", $$1, $$2}'

setup: ## Install Python 3.12 + dependencies (needs uv and the Temporal CLI)
	uv sync

test: ## 17 tests on Temporal's time-skipping server (~8 s; a 48 h expiry takes 2 s)
	uv run pytest

demo: ## The whole story in one process: submit, 4 clicks, PO created (starts its own Temporal)
	uv run approval-gate demo

crash: ## REAL crashes: kill -9 the worker AND the Temporal server mid-approval (~40 s)
	uv run python scripts/crash_test.py

temporal: ## Temporal dev server, state in data/temporal.db, UI on http://localhost:8233
	@mkdir -p data
	temporal server start-dev --db-filename data/temporal.db

worker: ## A worker (run several; kill any of them)
	uv run approval-gate worker

gateway: ## The HTTP gateway on :8090 (agent API + Slack interactions)
	uv run approval-gate gateway

mocks: ## Fake Slack on :8091 and fake procurement on :8092
	uv run approval-gate mock-slack & uv run approval-gate mock-erp; wait

submit: ## Agent submits the sample USD 50,000 request to the gateway
	@uv run python -c "import json;from approval_gate.testing import SAMPLE_REQUEST as r;print(json.dumps(r))" | \
	  curl -s -X POST localhost:8090/agent/purchase-requests -H 'authorization: Bearer dev-agent-token' -H 'content-type: application/json' -d @- ; echo

status: ## Status of the sample request, as the agent sees it
	@curl -s localhost:8090/agent/purchase-requests/agent-po-2026-1128-0001 -H 'authorization: Bearer dev-agent-token'; echo

reset: ## Delete local Temporal state
	rm -rf data
