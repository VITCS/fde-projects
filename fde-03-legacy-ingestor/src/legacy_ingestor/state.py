"""The pipeline's memory (one SQLite file). It makes runs:

  incremental : skip anything whose fingerprint hasn't changed (no re-OCR!)
  resumable   : a crash at file 9,000 of 10,000 doesn't redo the first 8,999
  auditable   : every source has a status, chunk count and last error
  safe        : failures go to a dead-letter list and are retried next run,
                instead of stopping the whole batch
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
  source_id   TEXT PRIMARY KEY,
  kind        TEXT NOT NULL,
  fingerprint TEXT NOT NULL,
  status      TEXT NOT NULL,          -- done | failed | duplicate | empty
  chunks      INTEGER DEFAULT 0,
  detail      TEXT,                   -- error message, or "duplicate of X"
  updated_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS signatures (  -- MinHash per document, for cross-run near-dup checks
  source_id TEXT PRIMARY KEY, signature BLOB NOT NULL, quality REAL NOT NULL, content_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS watermarks (name TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


class State:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.executescript(SCHEMA)

    def is_current(self, source_id: str, fingerprint: str) -> bool:
        row = self.db.execute("SELECT fingerprint, status FROM sources WHERE source_id = ?", (source_id,)).fetchone()
        return bool(row) and row[0] == fingerprint and row[1] in ("done", "duplicate", "empty")

    def record(self, source_id: str, kind: str, fingerprint: str, status: str, chunks: int = 0, detail: str | None = None) -> None:
        self.db.execute(
            "INSERT INTO sources VALUES (?,?,?,?,?,?,?) ON CONFLICT(source_id) DO UPDATE SET "
            "kind=excluded.kind, fingerprint=excluded.fingerprint, status=excluded.status, "
            "chunks=excluded.chunks, detail=excluded.detail, updated_at=excluded.updated_at",
            (source_id, kind, fingerprint, status, chunks, detail, datetime.now(timezone.utc).isoformat()),
        )
        self.db.commit()

    def failed(self) -> list[tuple[str, str]]:
        return self.db.execute("SELECT source_id, detail FROM sources WHERE status = 'failed'").fetchall()

    def save_signature(self, source_id: str, sig: np.ndarray, quality: float, chash: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO signatures VALUES (?,?,?,?)", (source_id, sig.tobytes(), quality, chash))
        self.db.commit()

    def drop_signature(self, source_id: str) -> None:
        self.db.execute("DELETE FROM signatures WHERE source_id = ?", (source_id,))
        self.db.commit()

    def signatures(self) -> dict[str, tuple[np.ndarray, float, str]]:
        rows = self.db.execute("SELECT source_id, signature, quality, content_hash FROM signatures").fetchall()
        return {r[0]: (np.frombuffer(r[1], dtype=np.uint64), r[2], r[3]) for r in rows}

    def get_watermark(self, name: str) -> str | None:
        row = self.db.execute("SELECT value FROM watermarks WHERE name = ?", (name,)).fetchone()
        return row[0] if row else None

    def set_watermark(self, name: str, value: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO watermarks VALUES (?,?)", (name, value))
        self.db.commit()

    def summary(self) -> dict[str, int]:
        return dict(self.db.execute("SELECT status, COUNT(*) FROM sources GROUP BY status").fetchall())
