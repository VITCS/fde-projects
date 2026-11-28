"""A tamper-evident, append-only audit log.

Compliance teams ask two questions: "who saw which real values, when?" and "how do
you know nobody edited the log?". Answers:

  1. APPEND-ONLY: SQLite triggers reject UPDATE and DELETE outright.
  2. HASH CHAIN: every entry stores the previous entry's hash, and its own hash is an
     HMAC over (previous hash + the entry). Change, delete or reorder one entry, even by
     editing the database file directly, and verify() points at the exact break.
  3. ANCHORS: the latest hash is periodically written somewhere the app can't rewrite
     (here an append-only file; in production S3 Object Lock, a ledger DB, or a ticket).
     That catches an attacker who rewrites the WHOLE chain with the key.

Entries never contain raw PII: token ids, kinds, counts, decisions. The log must not
become the most sensitive file in the company.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

GENESIS = "0" * 64


def canonical(obj: object) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


@dataclass
class VerifyResult:
    ok: bool
    entries: int
    first_bad_seq: int | None = None
    reason: str = ""
    head: str = GENESIS


class AuditLog:
    def __init__(self, path: str | Path, key: bytes, anchor_file: str | Path | None = None):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._key = key
        self._anchor = Path(anchor_file) if anchor_file else None
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.executescript("""
            PRAGMA journal_mode = WAL;
            CREATE TABLE IF NOT EXISTS audit (
              seq INTEGER PRIMARY KEY, ts REAL NOT NULL, tenant TEXT NOT NULL, actor TEXT NOT NULL,
              action TEXT NOT NULL, request_id TEXT NOT NULL, detail TEXT NOT NULL,
              prev_hash TEXT NOT NULL, hash TEXT NOT NULL);
            CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit
              BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
            CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit
              BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
        """)

    def _hash(self, prev: str, e: dict) -> str:
        return hmac.new(self._key, (prev + canonical(e)).encode(), hashlib.sha256).hexdigest()

    def append(self, tenant: str, actor: str, action: str, request_id: str, detail: dict) -> str:
        # BEGIN IMMEDIATE: one writer at a time, so two requests can't both chain onto the same head.
        self._db.execute("BEGIN IMMEDIATE")
        try:
            row = self._db.execute("SELECT seq, hash FROM audit ORDER BY seq DESC LIMIT 1").fetchone()
            seq, prev = (row[0] + 1, row[1]) if row else (1, GENESIS)
            entry = {"seq": seq, "ts": round(time.time(), 6), "tenant": tenant, "actor": actor,
                     "action": action, "request_id": request_id, "detail": detail}
            h = self._hash(prev, entry)
            self._db.execute("INSERT INTO audit VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                             (seq, entry["ts"], tenant, actor, action, request_id, canonical(detail), prev, h))
            self._db.execute("COMMIT")
            return h
        except BaseException:
            self._db.execute("ROLLBACK")
            raise

    def verify(self) -> VerifyResult:
        prev, n = GENESIS, 0
        expected_seq = 1
        for seq, ts, tenant, actor, action, rid, detail, prev_hash, h in self._db.execute(
                "SELECT seq, ts, tenant, actor, action, request_id, detail, prev_hash, hash FROM audit ORDER BY seq"):
            if seq != expected_seq:
                return VerifyResult(False, n, expected_seq, f"entry {expected_seq} is missing", prev)
            if prev_hash != prev:
                return VerifyResult(False, n, seq, "chain broken: prev_hash does not match the previous entry", prev)
            entry = {"seq": seq, "ts": ts, "tenant": tenant, "actor": actor, "action": action, "request_id": rid, "detail": json.loads(detail)}
            if not hmac.compare_digest(self._hash(prev, entry), h):
                return VerifyResult(False, n, seq, "entry was modified (hash mismatch)", prev)
            prev, n, expected_seq = h, n + 1, expected_seq + 1
        return VerifyResult(True, n, head=prev)

    def head(self) -> tuple[int, str]:
        row = self._db.execute("SELECT seq, hash FROM audit ORDER BY seq DESC LIMIT 1").fetchone()
        return (row[0], row[1]) if row else (0, GENESIS)

    def anchor(self) -> str | None:
        """Write the current head to the append-only anchor file (simulates WORM storage)."""
        if not self._anchor:
            return None
        seq, h = self.head()
        line = canonical({"ts": round(time.time(), 3), "seq": seq, "hash": h})
        self._anchor.parent.mkdir(parents=True, exist_ok=True)
        with self._anchor.open("a") as fh:
            fh.write(line + "\n")
        return line

    def check_anchors(self) -> tuple[bool, str]:
        """Every anchored (seq, hash) must still be on the chain. Catches a fully rewritten chain."""
        if not self._anchor or not self._anchor.exists():
            return True, "no anchors yet"
        for line in self._anchor.read_text().splitlines():
            a = json.loads(line)
            row = self._db.execute("SELECT hash FROM audit WHERE seq = ?", (a["seq"],)).fetchone()
            if a["seq"] and (not row or row[0] != a["hash"]):
                return False, f"anchor at seq {a['seq']} no longer matches the log"
        return True, "all anchors match"

    def entries(self, limit: int = 20) -> list[dict]:
        rows = self._db.execute("SELECT seq, ts, tenant, actor, action, request_id, detail FROM audit ORDER BY seq DESC LIMIT ?", (limit,))
        return [{"seq": r[0], "ts": r[1], "tenant": r[2], "actor": r[3], "action": r[4], "request_id": r[5], "detail": json.loads(r[6])} for r in rows]
