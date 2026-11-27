#!/usr/bin/env bash
# LOCAL SIMULATION. Creates a Kubernetes cluster (kind = "Kubernetes in Docker")
# plus a private registry, wired so the cluster pulls images from that registry.
# This plays the role of the bank's internal cluster + Harbor/Artifactory.
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
source "$ROOT/scripts/lib.sh"
need docker kind kubectl

CLUSTER="${CLUSTER:-airgap}"
REG_NAME="airgap-registry"
REG_PORT="${REG_PORT:-5001}"
REG_IMAGE="docker.io/library/registry:3.1.2"

# 1. The private registry, reachable from your laptop at localhost:5001.
if [[ "$(docker inspect -f '{{.State.Running}}' "$REG_NAME" 2>/dev/null || true)" != "true" ]]; then
  docker rm -f "$REG_NAME" >/dev/null 2>&1 || true
  docker run -d --restart=always -p "127.0.0.1:${REG_PORT}:5000" --name "$REG_NAME" "$REG_IMAGE" >/dev/null
fi
ok "registry $REG_NAME on localhost:$REG_PORT"

# 2. The cluster. containerd reads per-registry config from certs.d.
if ! kind get clusters 2>/dev/null | grep -qx "$CLUSTER"; then
  kind create cluster --name "$CLUSTER" --wait 120s --config - <<'EOF'
kind: Cluster
apiVersion: kind.x-k8s.io/v1alpha4
containerdConfigPatches:
  - |-
    [plugins."io.containerd.cri.v1.images".registry]
      config_path = "/etc/containerd/certs.d"
EOF
fi
ok "cluster kind-$CLUSTER"

# 3. Tell every node: "localhost:5001" really means the registry container.
for node in $(kind get nodes --name "$CLUSTER"); do
  docker exec "$node" mkdir -p "/etc/containerd/certs.d/localhost:${REG_PORT}"
  printf '[host."http://%s:5000"]\n' "$REG_NAME" | docker exec -i "$node" tee "/etc/containerd/certs.d/localhost:${REG_PORT}/hosts.toml" >/dev/null
done
docker network connect kind "$REG_NAME" 2>/dev/null || true
ok "nodes pull localhost:$REG_PORT/* from $REG_NAME"
kubectl config use-context "kind-$CLUSTER" >/dev/null
