#!/usr/bin/env bash
# Remove the local simulation: the kind cluster and the registry container.
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
source "$ROOT/scripts/lib.sh"
need docker kind
kind delete cluster --name "${CLUSTER:-airgap}"
docker rm -f airgap-registry >/dev/null 2>&1 || true
ok "cluster and registry removed"
