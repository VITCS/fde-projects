#!/usr/bin/env bash
# CONNECTED SIDE. Builds a single, self-verifying archive that contains EVERYTHING
# the air-gapped cluster will ever need: images, model weights, chart, installer.
#
#   ./scripts/bundle.sh                    # for this machine's CPU type
#   PLATFORM=linux/amd64 ./scripts/bundle.sh   # for typical x86 servers / EKS
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
source "$ROOT/scripts/lib.sh"
need docker helm curl tar
load_env "$ROOT"
cd "$ROOT"

PLATFORM="${PLATFORM:-$(detect_platform)}"
NAME="ai-stack-bundle-${BUNDLE_VERSION}-${PLATFORM//\//-}"
OUT="dist/$NAME"
rm -rf "$OUT" "$OUT.tar.gz" && mkdir -p "$OUT" .cache/models
say "Building $NAME"

# ---- 1. Model weights: download once, verify always -------------------------
fetch_model() { # url file sha
  local url="$1" file=".cache/models/$2" want="$3"
  [[ -f "$file" ]] || { say "Downloading $2"; curl -fL --retry 3 --progress-bar -o "$file.part" "$url" && mv "$file.part" "$file"; }
  local got; got="$(sha256 "$file" | awk '{print $1}')"
  [[ "$got" == "$want" ]] || die "Checksum mismatch for $2 (got $got). Delete it and retry; never ship it."
  ok "verified $2"
}
fetch_model "$CHAT_MODEL_URL" "$CHAT_MODEL_FILE" "$CHAT_MODEL_SHA256"
fetch_model "$EMBED_MODEL_URL" "$EMBED_MODEL_FILE" "$EMBED_MODEL_SHA256"

# ---- 2. Build our own images ------------------------------------------------
REFS=()
build() { # tag context dockerfile [build-args...]
  local tag="$1" ctx="$2" file="$3"; shift 3
  say "Building $tag"
  docker build --quiet --platform "$PLATFORM" -f "$file" "$@" -t "$tag" "$ctx" >/dev/null
  REFS+=("$tag")
}
build "$BUNDLE_REGISTRY/ai-stack/rag-api:$RAG_API_TAG" app/rag-api app/rag-api/Dockerfile --build-arg "NODE_BASE=$NODE_BASE"
build "$BUNDLE_REGISTRY/ai-stack/model-chat:$CHAT_MODEL_TAG" .cache/models models/Dockerfile \
  --build-arg "MODEL_BASE=$MODEL_BASE" --build-arg "MODEL_FILE=$CHAT_MODEL_FILE"
build "$BUNDLE_REGISTRY/ai-stack/model-embed:$EMBED_MODEL_TAG" .cache/models models/Dockerfile \
  --build-arg "MODEL_BASE=$MODEL_BASE" --build-arg "MODEL_FILE=$EMBED_MODEL_FILE"

# ---- 3. Pull third-party images and give them neutral bundle names ----------
for line in $UPSTREAM_IMAGES; do
  upstream="${line#*=}"
  ref="$(bundle_ref "${line%%=*}" "$upstream")"
  say "Pulling $upstream"
  docker pull --quiet --platform "$PLATFORM" "$upstream" >/dev/null
  docker tag "$upstream" "$ref"
  REFS+=("$ref")
done

# ---- 4. Completeness check: every image the chart renders MUST be in the bundle
say "Checking the chart only references bundled images"
WANTED="$(helm template check charts/ai-stack --set "global.imageRegistry=$BUNDLE_REGISTRY" \
  | awk '$1=="image:"{gsub(/"/,"",$2); print $2}' | sort -u)"
for img in $WANTED; do
  printf '%s\n' "${REFS[@]}" | grep -qxF "$img" || die "Chart uses $img but it is not in the bundle"
done
ok "all $(echo "$WANTED" | wc -l | tr -d ' ') chart images are bundled"

# ---- 5. Write the bundle ----------------------------------------------------
say "Saving ${#REFS[@]} images (this takes a minute)"
SAVE_ARGS=()
docker save --help 2>/dev/null | grep -q -- '--platform' && SAVE_ARGS=(--platform "$PLATFORM")
docker save ${SAVE_ARGS[@]+"${SAVE_ARGS[@]}"} -o "$OUT/images.tar" "${REFS[@]}"
printf '%s\n' "${REFS[@]}" > "$OUT/images.txt"
helm package charts/ai-stack -d "$OUT" >/dev/null
# The installer travels WITH the bundle: nothing to download on the inside.
mkdir -p "$OUT/scripts"
cp scripts/install.sh scripts/lib.sh "$OUT/scripts/" && cp airgap.env "$OUT/"
( cd "$OUT" && sha256 images.tar images.txt ./*.tgz airgap.env scripts/*.sh > SHA256SUMS )

tar -czf "$OUT.tar.gz" -C dist "$NAME"
ok "Bundle ready: $OUT.tar.gz ($(du -h "$OUT.tar.gz" | cut -f1))"
echo "   Carry it across the air gap, then:  tar -xzf $NAME.tar.gz && $NAME/scripts/install.sh --registry <your-registry>"
