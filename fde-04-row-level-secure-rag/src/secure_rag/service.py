"""The RAG flow, independent of HTTP (the API and the CLI both call this).

    question --embed--> vector                       (no session needed: no data touched)
    session(user) -> cache? -> hybrid search -> audit (one short transaction)
    generate answer from ONLY those chunks            (outside the transaction: may be slow)
    session(user) -> cache the answer                 (stamped with the user's fingerprint)
"""

from __future__ import annotations

import hashlib
from dataclasses import asdict

from psycopg.types.json import Jsonb

from . import cache
from .answer import generate
from .config import Settings
from .db import Database
from .search import search


class RagService:
    def __init__(self, settings: Settings, db: Database, embedder):
        self.settings = settings
        self.db = db
        self.embedder = embedder
        self.max_distance = float(settings.max_distance or embedder.max_distance)

    def ask(self, subject: str, question: str, k: int = 5, mode: str = "hybrid",
            actor: str | None = None, use_cache: bool = True) -> dict:
        qvec = self.embedder.embed_query(question)
        qhash = hashlib.sha256(question.encode()).hexdigest()
        key = cache.cache_key(question, k, mode, self.settings.generator)

        with self.db.as_user(subject) as conn:
            hit = cache.get(conn, key, self.settings.cache_ttl_seconds) if use_cache else None
            if hit is not None:
                _audit(conn, "query", qhash, [c["chunk_id"] for c in hit["citations"]],
                       {"cached": True, "actor": actor, "mode": mode})
                return {**hit, "cached": True}
            hits = search(conn, qvec, question, k=k, mode=mode, max_distance=self.max_distance)
            # Audit what was RETRIEVED (everything the model could have seen), not just what was cited.
            _audit(conn, "query", qhash, [h.chunk_id for h in hits], {"cached": False, "actor": actor, "mode": mode})

        answer = generate(question, hits, self.settings)
        result = {"answer": answer.text, "citations": answer.citations}

        if use_cache and answer.citations:
            with self.db.as_user(subject) as conn:
                cache.put(conn, key, result, [c["chunk_id"] for c in answer.citations])
        return {**result, "cached": False, "retrieved": [asdict(h) for h in hits]}

    def whoami(self, subject: str) -> dict:
        with self.db.as_user(subject) as conn:
            sub, principals, clearance = conn.execute(
                "SELECT rls.current_subject(), rls.my_principals(), rls.my_clearance()").fetchone()
        return {"subject": sub, "principals": principals, "clearance": clearance}

    def document(self, subject: str, document_id: str) -> dict | None:
        with self.db.as_user(subject) as conn:
            row = conn.execute("SELECT id, title, owner, classification, updated_at FROM app.documents WHERE id = %s",
                               (document_id,)).fetchone()
            if row:
                _audit(conn, "read_document", None, [], {"document_id": document_id})
        if row is None:
            return None   # same as "does not exist": the caller cannot tell the difference
        return {"id": row[0], "title": row[1], "owner": row[2], "classification": row[3],
                "updated_at": row[4].isoformat()}

    def chunk(self, subject: str, chunk_id: str) -> dict | None:
        with self.db.as_user(subject) as conn:
            row = conn.execute("SELECT id, document_id, section, content FROM app.chunks WHERE id = %s::uuid",
                               (chunk_id,)).fetchone()
            if row:
                _audit(conn, "read_chunk", None, [str(row[0])], {})
        if row is None:
            return None
        return {"chunk_id": str(row[0]), "document_id": row[1], "section": row[2], "content": row[3]}


def _audit(conn, action: str, qhash: str | None, chunk_ids: list[str], detail: dict) -> None:
    conn.execute("INSERT INTO app.audit_log (subject, action, query_sha256, chunk_ids, detail) "
                 "VALUES ('', %s, %s, %s::uuid[], %s)",   # subject '' is overwritten by a trigger
                 (action, qhash, chunk_ids, Jsonb(detail)))
