"""All settings in one place, read from environment variables (12-factor style).

Defaults are for the local Docker database ONLY. In production every password comes
from a secret manager, and DEV_MODE (which can mint test tokens) is off.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# Classification names <-> numbers. Higher number = more secret.
LEVELS = {"public": 0, "internal": 1, "confidential": 2, "restricted": 3}
LEVEL_NAMES = {v: k for k, v in LEVELS.items()}


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


@dataclass(frozen=True)
class Settings:
    host: str = field(default_factory=lambda: _env("PGHOST", "127.0.0.1"))
    port: int = field(default_factory=lambda: int(_env("PGPORT", "55432")))
    dbname: str = field(default_factory=lambda: _env("PGDATABASE", "secure_rag"))

    # One password per role. The superuser one is used ONLY by `migrate` and `audit`.
    admin_password: str = field(default_factory=lambda: _env("POSTGRES_PASSWORD", "postgres-dev-only"))
    auth_password: str = field(default_factory=lambda: _env("RAG_AUTH_PASSWORD", "auth-dev-only"))
    reader_password: str = field(default_factory=lambda: _env("RAG_READER_PASSWORD", "reader-dev-only"))
    ingest_password: str = field(default_factory=lambda: _env("RAG_INGEST_PASSWORD", "ingest-dev-only"))
    scim_password: str = field(default_factory=lambda: _env("RAG_SCIM_PASSWORD", "scim-dev-only"))

    # Identity: tokens come from your IdP / Project 1's broker. Locally, a dev issuer.
    jwt_issuer: str = field(default_factory=lambda: _env("JWT_ISSUER", "https://idp.acme.local"))
    jwt_audience: str = field(default_factory=lambda: _env("JWT_AUDIENCE", "secure-rag"))
    jwks_url: str = field(default_factory=lambda: _env("JWKS_URL", ""))   # empty = local key file
    keys_dir: Path = field(default_factory=lambda: Path(_env("KEYS_DIR", str(ROOT / "data" / "keys"))))
    dev_mode: bool = field(default_factory=lambda: _env("DEV_MODE", "0") == "1")

    session_ttl_seconds: int = field(default_factory=lambda: int(_env("SESSION_TTL_SECONDS", "30")))
    cache_ttl_seconds: int = field(default_factory=lambda: int(_env("CACHE_TTL_SECONDS", "600")))

    corpus_dir: Path = field(default_factory=lambda: Path(_env("CORPUS_DIR", str(ROOT / "corpus"))))
    embedder: str = field(default_factory=lambda: _env("EMBEDDER", "fastembed"))   # fastembed | hash
    # Empty = use the embedder's measured default (embed.py).
    max_distance: str = field(default_factory=lambda: _env("MAX_DISTANCE", ""))
    dense_model: str = field(default_factory=lambda: _env("DENSE_MODEL", "BAAI/bge-small-en-v1.5"))
    model_cache: str = field(default_factory=lambda: _env("FASTEMBED_CACHE_PATH", str(ROOT / "data" / "models")))

    # Answer generation: "extractive" needs nothing; "openai" = any OpenAI-compatible
    # endpoint, e.g. the llama.cpp server from Project 2 (stays inside your network).
    generator: str = field(default_factory=lambda: _env("GENERATOR", "extractive"))
    llm_base_url: str = field(default_factory=lambda: _env("LLM_BASE_URL", "http://127.0.0.1:8080/v1"))
    llm_model: str = field(default_factory=lambda: _env("LLM_MODEL", "local"))

    def url(self, role: str) -> str:
        """Connection string for one role. Each role has its own password."""
        user, password = {
            "admin": ("postgres", self.admin_password),
            "auth": ("rag_auth", self.auth_password),
            "reader": ("rag_reader", self.reader_password),
            "ingest": ("rag_ingest", self.ingest_password),
            "scim": ("rag_scim", self.scim_password),
        }[role]
        from psycopg.conninfo import make_conninfo  # quotes special characters in passwords

        return make_conninfo(host=self.host, port=self.port, dbname=self.dbname, user=user,
                             password=password, application_name=f"secure-rag:{role}")

    def with_db(self, dbname: str) -> "Settings":
        """Same settings, different database (used by tests and the benchmark)."""
        from dataclasses import replace

        return replace(self, dbname=dbname)
