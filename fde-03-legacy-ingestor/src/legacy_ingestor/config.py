"""All settings, overridable with environment variables (12-factor style)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


@dataclass
class Settings:
    raw_dir: Path = field(default_factory=lambda: Path(_env("RAW_DIR", "data/raw")))
    out_dir: Path = field(default_factory=lambda: Path(_env("OUT_DIR", "data/out")))
    # Qdrant: a local folder by default (no server). Set QDRANT_URL to use a server.
    qdrant_path: Path = field(default_factory=lambda: Path(_env("QDRANT_PATH", "data/qdrant")))
    qdrant_url: str | None = field(default_factory=lambda: os.environ.get("QDRANT_URL"))
    collection: str = field(default_factory=lambda: _env("COLLECTION", "legacy"))

    ocr_dpi: int = field(default_factory=lambda: int(_env("OCR_DPI", "300")))
    ocr_lang: str = field(default_factory=lambda: _env("OCR_LANG", "eng"))
    low_confidence: float = field(default_factory=lambda: float(_env("LOW_CONFIDENCE", "70")))
    workers: int = field(default_factory=lambda: int(_env("WORKERS", str(max(1, (os.cpu_count() or 2) - 1)))))

    chunk_tokens: int = field(default_factory=lambda: int(_env("CHUNK_TOKENS", "220")))
    overlap_tokens: int = field(default_factory=lambda: int(_env("OVERLAP_TOKENS", "40")))
    near_dup_threshold: float = field(default_factory=lambda: float(_env("NEAR_DUP_THRESHOLD", "0.8")))

    dense_model: str = field(default_factory=lambda: _env("DENSE_MODEL", "BAAI/bge-small-en-v1.5"))
    sparse_model: str = field(default_factory=lambda: _env("SPARSE_MODEL", "Qdrant/bm25"))
    embed_batch: int = field(default_factory=lambda: int(_env("EMBED_BATCH", "64")))
    # "hash" = tiny offline embedder for tests only. Never use it for real search.
    embedder: str = field(default_factory=lambda: _env("EMBEDDER", "fastembed"))

    # Key for PII pseudonyms. In production: from a secrets manager, never this default.
    pii_key: str = field(default_factory=lambda: _env("PII_HMAC_KEY", "dev-only-change-me"))
    codepage: str = field(default_factory=lambda: _env("CODEPAGE", "cp037"))

    @property
    def state_db(self) -> Path:
        return self.out_dir / "state.sqlite"
