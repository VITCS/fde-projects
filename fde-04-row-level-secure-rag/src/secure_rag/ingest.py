"""Load the corpus into PostgreSQL as `rag_ingest`.

Security properties of this step:
  * Every document must name principals that EXIST in the directory. A typo like
    "group:deal-falcom" in a deny list would silently weaken an ethical wall, so the
    document is refused (and its previous version, if any, stays as it was).
  * Labels are written once, on the document. Chunk labels are derived by a trigger.
  * A document deleted at the source is deleted here (chunks cascade). Stale copies of
    deleted documents are a classic leak.
  * Each document is replaced in ONE transaction: readers see the old version or the new
    one, never a mix of new chunks with old labels.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from psycopg.types.json import Jsonb

from .config import Settings
from .corpus import LabelError, SourceDoc, chunk_document, embedding_text, load_corpus
from .db import connect

NAMESPACE = uuid.UUID("6f1c3a52-6a39-4b8e-9d7e-0d4b8a6f2c11")


@dataclass
class IngestReport:
    indexed: list[str] = field(default_factory=list)
    unchanged: int = 0
    deleted: list[str] = field(default_factory=list)
    refused: dict[str, str] = field(default_factory=dict)
    chunks: int = 0


def chunk_id(document_id: str, ordinal: int) -> uuid.UUID:
    """Deterministic: re-ingesting the same document produces the same chunk IDs."""
    return uuid.uuid5(NAMESPACE, f"{document_id}#{ordinal}")


def ingest(settings: Settings, embedder, log=print) -> IngestReport:
    report = IngestReport()
    docs = load_corpus(settings.corpus_dir / "docs")
    # autocommit: each `with conn.transaction()` below is then a real, separate transaction.
    with connect(settings, "ingest", autocommit=True) as conn:
        known = {r[0] for r in conn.execute("SELECT id FROM rls.principals WHERE active")}
        existing = dict(conn.execute("SELECT id, content_hash FROM app.documents").fetchall())

        def content_hash(d: SourceDoc) -> str:
            return f"{d.content_hash}:{embedder.name}"   # a new embedding model -> re-embed everything

        for doc in docs:
            unknown = sorted(doc.principals() - known)
            if unknown:
                report.refused[doc.id] = f"unknown principals: {', '.join(unknown)}"
                log(f"  REFUSED {doc.id}: unknown principals {unknown}")
                continue
            if existing.get(doc.id) == content_hash(doc):
                report.unchanged += 1
                continue
            report.chunks += _replace_document(conn, doc, content_hash(doc), embedder)
            report.indexed.append(doc.id)
            log(f"  indexed {doc.id}")

        gone = sorted(set(existing) - {d.id for d in docs})
        if gone:
            conn.execute("DELETE FROM app.documents WHERE id = ANY(%s)", (gone,))
            report.deleted = gone
            log(f"  deleted (no longer in source): {', '.join(gone)}")

        if report.indexed or report.deleted:
            # New or changed content: every cached answer may now be wrong. Drop them all.
            conn.execute("TRUNCATE app.answer_cache")
        conn.execute("INSERT INTO app.audit_log (action, detail) VALUES ('ingest', %s)",
                     (Jsonb({"indexed": report.indexed, "deleted": report.deleted,
                             "refused": report.refused, "unchanged": report.unchanged}),))
    return report


def _replace_document(conn, doc: SourceDoc, content_hash: str, embedder) -> int:
    drafts = chunk_document(doc)
    if not drafts:
        raise LabelError(f"{doc.id}: no content")
    vectors = embedder.embed_documents([embedding_text(doc, c) for c in drafts])  # before the transaction
    with conn.transaction():
        conn.execute(
            """INSERT INTO app.documents (id, title, source_uri, owner, classification, acl, deny,
                                          embargo_until, content_hash, updated_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, now())
               ON CONFLICT (id) DO UPDATE SET title = EXCLUDED.title, source_uri = EXCLUDED.source_uri,
                 owner = EXCLUDED.owner, classification = EXCLUDED.classification, acl = EXCLUDED.acl,
                 deny = EXCLUDED.deny, embargo_until = EXCLUDED.embargo_until,
                 content_hash = EXCLUDED.content_hash, updated_at = now()""",
            (doc.id, doc.title, doc.source_uri, doc.owner, doc.classification, doc.acl, doc.deny,
             doc.embargo_until, content_hash),
        )
        conn.execute("DELETE FROM app.chunks WHERE document_id = %s", (doc.id,))
        with conn.cursor() as cur:
            # Note what is NOT here: acl, deny, classification, embargo. The trigger fills them in.
            cur.executemany(
                """INSERT INTO app.chunks (id, document_id, ordinal, section, content,
                                           section_classification, section_acl, embedding)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                [(chunk_id(doc.id, c.ordinal), doc.id, c.ordinal, c.section, c.content,
                  c.section_classification, c.section_acl, v) for c, v in zip(drafts, vectors)],
            )
    return len(drafts)
