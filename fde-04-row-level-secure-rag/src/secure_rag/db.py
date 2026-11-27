"""Database plumbing: migrations, connection pools, and the ONE way to read content.

The golden rule of this file: the API never touches content without a session.
`Database.as_user()` is the only door to the reader pool, and it always
  1. asks the database (as rag_auth) to open a session for a verified user,
  2. borrows a reader connection and starts a transaction,
  3. puts the session token in a TRANSACTION-LOCAL setting (gone at COMMIT/ROLLBACK).
Row-level security does the rest. There is no `WHERE acl ...` anywhere in Python.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

import psycopg
from pgvector.psycopg import register_vector
from psycopg import sql
from psycopg_pool import ConnectionPool

from .config import ROOT, Settings

MIGRATIONS = sorted((ROOT / "db").glob("*.sql"))
APP_ROLES = ["rag_auth", "rag_reader", "rag_ingest", "rag_scim"]


def migrate(settings: Settings) -> None:
    """Create the database (if needed), the roles, the schema and the policies."""
    with psycopg.connect(settings.with_db("postgres").url("admin"), autocommit=True) as conn:
        if not conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (settings.dbname,)).fetchone():
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(settings.dbname)))

    passwords = {
        "rag_auth": settings.auth_password,
        "rag_reader": settings.reader_password,
        "rag_ingest": settings.ingest_password,
        "rag_scim": settings.scim_password,
    }
    with psycopg.connect(settings.url("admin"), autocommit=True) as conn:
        conn.execute(MIGRATIONS[0].read_text())                       # 000_roles.sql
        for role, password in passwords.items():
            conn.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(role), sql.Literal(password)))
        # Only our roles may even connect to this database.
        db = sql.Identifier(settings.dbname)
        conn.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(db))
        conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
            db, sql.SQL(", ").join(map(sql.Identifier, APP_ROLES))))
        for path in MIGRATIONS[1:]:                                    # 001_schema, 002_security
            conn.execute(path.read_text())


def _configure(conn: psycopg.Connection) -> None:
    register_vector(conn)   # lets us pass Python lists/numpy arrays as `vector` parameters
    conn.commit()


def _reset(conn: psycopg.Connection) -> None:
    # Defence in depth: undo any session-level SET before the connection is reused.
    conn.execute("RESET ALL")
    conn.commit()


class Database:
    def __init__(self, settings: Settings, max_size: int = 10):
        self.settings = settings
        self._auth = ConnectionPool(settings.url("auth"), min_size=1, max_size=max_size,
                                    kwargs={"autocommit": True}, name="auth", open=True)
        self._reader = ConnectionPool(settings.url("reader"), min_size=1, max_size=max_size,
                                      configure=_configure, reset=_reset, name="reader", open=True)

    def close(self) -> None:
        self._auth.close()
        self._reader.close()

    def open_session(self, subject: str) -> str:
        """Verified user -> random session token. Raises if the user is unknown or inactive."""
        with self._auth.connection() as conn:
            row = conn.execute("SELECT rls.open_session(%s, %s)",
                               (subject, self.settings.session_ttl_seconds)).fetchone()
        return row[0]

    @contextmanager
    def as_user(self, subject: str) -> Iterator[psycopg.Connection]:
        """A reader connection inside a transaction that can see exactly what `subject` may see."""
        token = self.open_session(subject)
        with self._reader.connection() as conn:
            with conn.transaction():
                # is_local = true  ->  SET LOCAL semantics: the token disappears at the end of this
                # transaction, so a pooled connection can never carry one user's identity to the next.
                conn.execute("SELECT set_config('rag.session', %s, true)", (token,))
                yield conn

    @contextmanager
    def raw_reader(self) -> Iterator[psycopg.Connection]:
        """A reader connection WITHOUT a session. Only the self-check uses this (to prove it sees nothing)."""
        with self._reader.connection() as conn:
            yield conn


def connect(settings: Settings, role: str, **kwargs) -> psycopg.Connection:
    """A plain connection as one role (ingest, scim, admin): for CLI jobs, not for the API."""
    conn = psycopg.connect(settings.url(role), **kwargs)
    if role in ("ingest", "reader"):
        register_vector(conn)
    return conn
