"""Replay cache: the same prompt to the same agent version gives the stored answer.

Re-running a 500-ticket replay should cost nothing unless something changed. The key is
a hash of the agent version, the model and the full prompt, so changing the prompt, the
model, the retrieved articles or the cleaning logic invalidates exactly the tickets it
affects.
"""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path


class Cache:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.execute("CREATE TABLE IF NOT EXISTS answers (key TEXT PRIMARY KEY, agent TEXT, response TEXT)")
        self.hits = self.misses = 0

    @staticmethod
    def key(agent: str, prompt: str) -> str:
        return hashlib.sha256(f"{agent}\n{prompt}".encode()).hexdigest()

    def get(self, agent: str, prompt: str) -> str | None:
        row = self.db.execute("SELECT response FROM answers WHERE key = ?", (self.key(agent, prompt),)).fetchone()
        if row:
            self.hits += 1
        else:
            self.misses += 1
        return row[0] if row else None

    def put(self, agent: str, prompt: str, response: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO answers VALUES (?, ?, ?)", (self.key(agent, prompt), agent, response))
        self.db.commit()
