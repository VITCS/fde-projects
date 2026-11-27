# One-click targets. Run `make help` to list them.
REGISTRY  ?= localhost:5001
NAMESPACE ?= ai
RELEASE   ?= ai
PLATFORM  ?=
export PLATFORM

.PHONY: help demo bundle kind-up cut-cable reconnect install verify test down tf-check

help: ## Show this help
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  \033[36m%-11s\033[0m %s\n", $$1, $$2}'

demo: kind-up cut-cable bundle install verify ## ⭐ Whole story on your laptop: cluster → air gap → bundle → install → prove

bundle: ## Connected side: build dist/ai-stack-bundle-*.tar.gz
	./scripts/bundle.sh

kind-up: ## Local: kind cluster + private registry
	./scripts/kind-up.sh

cut-cable: ## Local: block all public egress from the cluster nodes
	./scripts/cut-the-cable.sh

reconnect: ## Local: undo cut-cable
	./scripts/cut-the-cable.sh --undo

install: ## Air-gapped side: verify, push to REGISTRY (default localhost:5001), helm install, helm test
	./scripts/install.sh --registry $(REGISTRY) --namespace $(NAMESPACE) --release $(RELEASE)

verify: ## Prove nodes can't reach the internet but can reach the registry
	REGISTRY=$(REGISTRY) ./scripts/verify-airgap.sh

test: ## Re-run the in-cluster proofs
	helm test $(RELEASE) -n $(NAMESPACE) --logs

down: ## Delete the local cluster and registry
	./scripts/kind-down.sh

tf-check: ## Terraform: format, validate, forbid internet gateways, run policy tests (offline)
	@! grep -nE 'resource "aws_(internet_gateway|nat_gateway|egress_only_internet_gateway|eip)"' terraform/*.tf || (echo "✖ internet/NAT gateway found in terraform/" && exit 1)
	cd terraform && terraform fmt -check -recursive && terraform init -backend=false -input=false >/dev/null && terraform validate && terraform test
