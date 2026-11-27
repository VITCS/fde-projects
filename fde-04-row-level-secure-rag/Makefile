# One command per step. `make help` lists them.
U ?= jordan
Q ?= What price are we paying for the acquisition?

.PHONY: help setup db-up db-down migrate directory ingest demo ask compare whoami doctor serve redteam test bench audit reset docker-demo

help: ## Show this help
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  \033[36m%-10s\033[0m %s\n", $$1, $$2}'

setup: ## Install Python 3.12 + dependencies into .venv (needs uv)
	uv sync

db-up: ## Start PostgreSQL 17 + pgvector in Docker and wait until it is ready
	docker compose up -d --wait db

db-down: ## Stop the database (data is kept in a Docker volume)
	docker compose down

migrate: ## Create roles, schema and row-level security policies
	uv run secure-rag migrate

directory: ## Sync users, groups and memberships from corpus/directory.toml
	uv run secure-rag directory sync

ingest: ## Load corpus/docs (incremental: re-run any time)
	uv run secure-rag ingest

demo: db-up migrate directory ingest ## Everything above, in order
	@echo "\nReady. Try: make compare"

ask: ## Ask as one user: make ask U=sam Q="..."
	uv run secure-rag ask $(U) "$(Q)" --show-retrieved

compare: ## Ask the same question as every user
	@for u in jordan casey priya morgan riley avery sam drew; do echo "\n=== $$u ==="; uv run secure-rag ask $$u "$(Q)" --no-cache || true; done

whoami: ## Show a user's resolved groups: make whoami U=riley
	uv run secure-rag whoami $(U)

doctor: ## Posture checks as the API's role (try ROLE=ingest to see failures)
	uv run secure-rag doctor --role $(or $(ROLE),reader)

serve: ## Run the API + demo page on http://127.0.0.1:8000 (dev tokens enabled)
	uv run secure-rag serve --dev

redteam: ## Attack every user x every forbidden section; fails on any leak
	uv run secure-rag redteam

test: ## Run the test suite (needs the database: make db-up)
	uv run pytest

bench: ## Measure RLS overhead and the filtered-vector-search problem
	uv run python scripts/benchmark.py

audit: ## Show the latest audit log entries (superuser)
	uv run secure-rag audit

docker-demo: ## No local Python? Run everything in containers, API on http://127.0.0.1:8000
	docker compose --profile api build api
	docker compose --profile api run --rm api sh -c "secure-rag migrate && secure-rag directory sync && secure-rag ingest"
	docker compose --profile api up -d --wait api

reset: ## Delete the database volume, keys and models
	docker compose --profile api down -v
	rm -rf data
