"""Settings from environment variables. Defaults are for local development ONLY."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# Who may see what. The proxy decides per caller role, never the model or the client.
DEFAULT_POLICIES = {
    "support":    {"SSN": "last4", "CARD": "last4"},   # agents see ***-**-6789 and VISA •••• 1111
    "backoffice": {"SSN": "full",  "CARD": "full"},    # case handlers with a legal basis
    "analytics":  {"SSN": "token", "CARD": "token"},   # never sees values, only stable ids
}

DEFAULT_KEYS = {
    "dev-support-key":    {"tenant": "acme", "role": "support",    "actor": "agent-17"},
    "dev-backoffice-key": {"tenant": "acme", "role": "backoffice", "actor": "case-handler-3"},
    "dev-analytics-key":  {"tenant": "acme", "role": "analytics",  "actor": "bi-pipeline"},
    "dev-globex-key":     {"tenant": "globex", "role": "backoffice", "actor": "globex-ops"},
}


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


def _master_key() -> bytes:
    raw = os.environ.get("MASTER_KEY")
    if raw:
        key = base64.b64decode(raw)
        if len(key) != 32:
            raise SystemExit("MASTER_KEY must be 32 bytes, base64-encoded (openssl rand -base64 32)")
        return key
    print("WARNING: MASTER_KEY not set; using an insecure development key", file=sys.stderr)
    return hashlib.sha256(b"pii-proxy development key - never use in production").digest()


@dataclass
class Settings:
    upstream_openai: str = field(default_factory=lambda: _env("UPSTREAM_OPENAI_URL", "http://127.0.0.1:11434/v1"))
    upstream_anthropic: str = field(default_factory=lambda: _env("UPSTREAM_ANTHROPIC_URL", "https://api.anthropic.com"))
    upstream_api_key: str = field(default_factory=lambda: _env("UPSTREAM_API_KEY", ""))
    master_key: bytes = field(default_factory=_master_key)
    data_dir: Path = field(default_factory=lambda: Path(_env("DATA_DIR", str(ROOT / "data"))))
    include_brand: bool = field(default_factory=lambda: _env("INCLUDE_CARD_BRAND", "1") == "1")
    keys: dict = field(default_factory=lambda: json.loads(_env("PROXY_KEYS", json.dumps(DEFAULT_KEYS))))
    policies: dict = field(default_factory=lambda: json.loads(_env("POLICIES", json.dumps(DEFAULT_POLICIES))))
    anchor_every: int = field(default_factory=lambda: int(_env("AUDIT_ANCHOR_EVERY", "100")))
    timeout_s: float = field(default_factory=lambda: float(_env("UPSTREAM_TIMEOUT_S", "300")))

    @property
    def vault_path(self) -> Path:
        return self.data_dir / "vault.db"

    @property
    def audit_path(self) -> Path:
        return self.data_dir / "audit.db"

    @property
    def anchor_path(self) -> Path:
        return self.data_dir / "anchors.log"

    @property
    def audit_key(self) -> bytes:
        return hashlib.sha256(b"audit-chain|" + self.master_key).digest()
