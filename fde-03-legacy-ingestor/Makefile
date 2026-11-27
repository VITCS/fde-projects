# One command per step. `make help` lists them.
Q ?= What is the overdraft fee per item?

.PHONY: help setup samples ingest search eval test bench reset docker-build docker-run

help: ## Show this help
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  \033[36m%-13s\033[0m %s\n", $$1, $$2}'

setup: ## Install Python 3.12 + all dependencies into .venv (needs uv + tesseract)
	uv sync

samples: ## Generate the messy sample archive into data/raw
	uv run legacy-ingestor samples

ingest: ## Run the pipeline (incremental: re-run any time)
	uv run legacy-ingestor ingest

search: ## Search: make search Q="your question"
	uv run legacy-ingestor search "$(Q)"

eval: ## Measure retrieval quality: sparse vs dense vs hybrid
	uv run legacy-ingestor eval

test: ## Run the test suite (offline, ~10 s)
	uv run pytest

bench: ## Measure what each OCR optimisation buys
	uv run python scripts/benchmark.py

reset: ## Delete generated data, state and the vector store
	rm -rf data

docker-build: ## Build the container (Tesseract included)
	docker build -t legacy-ingestor .

docker-run: ## Run samples + ingest + eval inside the container
	docker run --rm -v "$(PWD)/data:/app/data" legacy-ingestor sh -c "legacy-ingestor samples && legacy-ingestor ingest && legacy-ingestor eval"
