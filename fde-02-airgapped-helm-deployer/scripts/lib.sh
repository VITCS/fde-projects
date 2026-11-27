#!/usr/bin/env bash
# Shared helpers, sourced by the other scripts.  `source scripts/lib.sh`

set -euo pipefail

say()  { printf '\033[1;34m▶ %s\033[0m\n' "$*"; }
ok()   { printf '\033[1;32m✔ %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m! %s\033[0m\n' "$*"; }
die()  { printf '\033[1;31m✖ %s\033[0m\n' "$*" >&2; exit 1; }

# Fail early, with a clear message, if a tool is missing.
need() { for t in "$@"; do command -v "$t" >/dev/null || die "'$t' is not installed (see the setup guide)"; done; }

# sha256 that works on macOS (shasum) and Linux (sha256sum).
sha256() { if command -v sha256sum >/dev/null; then sha256sum "$@"; else shasum -a 256 "$@"; fi; }

# linux/arm64 on Apple Silicon, linux/amd64 on most servers. Override with PLATFORM=...
detect_platform() {
  case "$(docker info --format '{{.Architecture}}')" in
    aarch64|arm64) echo linux/arm64 ;;
    *) echo linux/amd64 ;;
  esac
}

# Load airgap.env from the folder it sits in (project root OR an unpacked bundle).
load_env() {
  local f="$1/airgap.env"
  [[ -f "$f" ]] || die "airgap.env not found in $1"
  # shellcheck disable=SC1090
  source "$f"
}

# "postgres=docker.io/library/postgres:17.12-alpine3.24" → bundle ref "airgap.local/ai-stack/postgres:17.12-alpine3.24"
bundle_ref() { local name="$1" upstream="$2"; echo "${BUNDLE_REGISTRY}/ai-stack/${name}:${upstream##*:}"; }
