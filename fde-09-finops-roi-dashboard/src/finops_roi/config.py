"""Settings from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


@dataclass
class Settings:
    db_path: Path = field(default_factory=lambda: Path(os.environ.get("DB_PATH", str(ROOT / "data" / "northwind.db"))))
    prices_path: Path = field(default_factory=lambda: Path(os.environ.get("PRICES_PATH", str(ROOT / "config" / "prices.json"))))
    ingest_token: str = field(default_factory=lambda: os.environ.get("INGEST_TOKEN", "dev-ingest-token"))
    report_token: str = field(default_factory=lambda: os.environ.get("REPORT_TOKEN", ""))   # empty = open (local dev)
    customer: str = field(default_factory=lambda: os.environ.get("CUSTOMER_NAME", "Northwind Mutual"))
    bootstrap: int = field(default_factory=lambda: int(os.environ.get("BOOTSTRAP", "400")))
