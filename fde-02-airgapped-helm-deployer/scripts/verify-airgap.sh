#!/usr/bin/env bash
# Evidence for the security review: the NODES cannot reach the internet, cannot
# pull public images, and CAN pull from the private registry.
# (The pod-level proof is `helm test`, which install.sh runs.)
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
source "$ROOT/scripts/lib.sh"
need docker kind
load_env "$ROOT"
CLUSTER="${CLUSTER:-airgap}"
REGISTRY="${REGISTRY:-localhost:5001}"
fail=0

for node in $(kind get nodes --name "$CLUSTER"); do
  say "Checking $node"
  if docker exec "$node" curl -sS -m 5 -o /dev/null https://registry-1.docker.io/v2/ 2>/dev/null; then
    warn "LEAK: $node reached registry-1.docker.io"; fail=1
  else ok "cannot reach Docker Hub"; fi

  if docker exec "$node" curl -sS -m 5 -o /dev/null https://huggingface.co 2>/dev/null; then
    warn "LEAK: $node reached huggingface.co"; fail=1
  else ok "cannot reach Hugging Face"; fi

  if docker exec "$node" timeout 25 crictl pull docker.io/library/busybox:1.37.0-musl >/dev/null 2>&1; then
    warn "LEAK: $node pulled a public image"; fail=1
  else ok "cannot pull public images"; fi

  if docker exec "$node" timeout 60 crictl pull "$REGISTRY/ai-stack/rag-api:$RAG_API_TAG" >/dev/null 2>&1; then
    ok "CAN pull from the private registry ($REGISTRY)"
  else warn "cannot pull from the private registry — did install.sh push the images?"; fail=1; fi
done

[[ $fail -eq 0 ]] && ok "Air gap verified." || die "Air gap verification FAILED."
