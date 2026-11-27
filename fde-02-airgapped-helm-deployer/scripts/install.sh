#!/usr/bin/env bash
# INSIDE THE AIR GAP. Verifies the bundle, loads images into the private registry,
# installs the chart, and proves the result with `helm test`. Needs only:
# docker (or a compatible CLI), kubectl, helm — and NO internet.
#
#   ./scripts/install.sh --registry registry.bank.internal:5000 [--bundle DIR]
#                        [--namespace ai] [--release ai] [--values extra.yaml] [--skip-push]
HERE="$(cd "$(dirname "$0")" && pwd)"
source "$HERE/lib.sh"
need docker kubectl helm

REGISTRY="" BUNDLE="" NAMESPACE="ai" RELEASE="ai" VALUES=() SKIP_PUSH=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --registry) REGISTRY="$2"; shift 2 ;;
    --bundle) BUNDLE="$2"; shift 2 ;;
    --namespace) NAMESPACE="$2"; shift 2 ;;
    --release) RELEASE="$2"; shift 2 ;;
    --values) VALUES+=(-f "$2"); shift 2 ;;
    --skip-push) SKIP_PUSH=1; shift ;;
    *) die "unknown option $1" ;;
  esac
done
[[ -n "$REGISTRY" ]] || die "--registry is required (e.g. localhost:5001)"

# Inside a bundle the script sits in <bundle>/scripts; in the repo, use the newest dist/ bundle.
if [[ -z "$BUNDLE" ]]; then
  if [[ -f "$HERE/../images.tar" ]]; then BUNDLE="$HERE/.."
  else BUNDLE="$(ls -dt "$HERE"/../dist/ai-stack-bundle-*/ 2>/dev/null | head -1)"; fi
fi
[[ -n "$BUNDLE" && -f "$BUNDLE/images.tar" ]] || die "No bundle found. Run ./scripts/bundle.sh first, or pass --bundle"
BUNDLE="$(cd "$BUNDLE" && pwd)"
load_env "$BUNDLE"

# ---- 1. Trust nothing: verify every file against SHA256SUMS ------------------
say "Verifying bundle integrity"
( cd "$BUNDLE" && sha256 -c SHA256SUMS --quiet ) || die "Bundle is corrupted or was tampered with. STOP."
ok "checksums match"

# ---- 2. Load images and push them to the customer's registry ----------------
if [[ $SKIP_PUSH -eq 0 ]]; then
  say "Loading images into the local Docker engine"
  docker load -q -i "$BUNDLE/images.tar" >/dev/null
  while read -r ref; do
    target="$REGISTRY/${ref#"$BUNDLE_REGISTRY"/}"
    docker tag "$ref" "$target"
    docker push -q "$target" >/dev/null
    ok "pushed $target"
  done < "$BUNDLE/images.txt"
fi

# ---- 3. A locked-down namespace (Pod Security Standard: restricted) ---------
kubectl apply -f - >/dev/null <<EOF
apiVersion: v1
kind: Namespace
metadata:
  name: $NAMESPACE
  labels:
    pod-security.kubernetes.io/enforce: restricted
    pod-security.kubernetes.io/warn: restricted
EOF
ok "namespace $NAMESPACE (pod-security: restricted)"

# ---- 4. Install / upgrade the chart -----------------------------------------
say "Installing chart (first start loads the models; allow a few minutes)"
helm upgrade --install "$RELEASE" "$BUNDLE"/ai-stack-*.tgz \
  --namespace "$NAMESPACE" \
  --set "global.imageRegistry=$REGISTRY" \
  "${VALUES[@]+"${VALUES[@]}"}" \
  --wait --timeout 15m
ok "release $RELEASE is up"

# ---- 5. Prove it -------------------------------------------------------------
say "Running in-cluster proofs (zero egress + offline RAG)"
helm test "$RELEASE" --namespace "$NAMESPACE" --logs --timeout 10m
ok "Done. Try: kubectl -n $NAMESPACE port-forward svc/$RELEASE-rag-api 8000:80"
