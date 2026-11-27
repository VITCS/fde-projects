"""An answer cache that cannot leak across users.

The classic RAG cache bug: key = hash(question). The CFO asks "What are we paying
for Brightline?", the answer is cached, and an intern who types the same words gets
the CFO's answer without retrieval ever running. Retrieval-layer security, bypassed.

Two independent defences here:
  1. The database stamps every cache row with the asker's FINGERPRINT (hash of their
     principals + clearance), and RLS only shows you rows with YOUR fingerprint.
     Notice the app never passes a fingerprint: it can't get it wrong.
  2. On a hit we re-check that every cited chunk is STILL visible. If access was
     revoked a minute ago, the cached answer is thrown away.
"""

from __future__ import annotations

import hashlib
import re

from psycopg.types.json import Jsonb


def cache_key(question: str, k: int, mode: str, generator: str) -> str:
    normalized = re.sub(r"\s+", " ", question.strip().lower())
    return hashlib.sha256(f"{normalized}|{k}|{mode}|{generator}".encode()).hexdigest()


def get(conn, key: str, ttl_seconds: int) -> dict | None:
    row = conn.execute(
        """SELECT answer, chunk_ids FROM app.answer_cache
           WHERE cache_key = %s AND created_at > now() - make_interval(secs => %s)""",
        (key, ttl_seconds),
    ).fetchone()
    if row is None:
        return None
    answer, chunk_ids = row
    visible = conn.execute("SELECT count(*) FROM app.chunks WHERE id = ANY(%s)", (chunk_ids,)).fetchone()[0]
    if visible != len(chunk_ids):
        conn.execute("DELETE FROM app.answer_cache WHERE cache_key = %s", (key,))
        return None
    return answer


def put(conn, key: str, answer: dict, chunk_ids: list[str]) -> None:
    conn.execute(
        """INSERT INTO app.answer_cache (cache_key, fingerprint, answer, chunk_ids)
           VALUES (%s, '', %s, %s::uuid[])      -- '' is replaced by the cache_stamp trigger
           ON CONFLICT (cache_key, fingerprint)
           DO UPDATE SET answer = EXCLUDED.answer, chunk_ids = EXCLUDED.chunk_ids, created_at = now()""",
        (key, Jsonb(answer), chunk_ids),
    )
