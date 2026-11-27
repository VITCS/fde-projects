"""Shared fixtures. Database tests run against a throw-away database, `secure_rag_test`,
rebuilt from scratch on every run, using the fast HashEmbedder (security must not
depend on the embedding model)."""

from __future__ import annotations

from dataclasses import replace

import psycopg
import pytest
from psycopg import sql

from secure_rag.config import Settings
from secure_rag.db import Database, connect, migrate
from secure_rag.directory import sync
from secure_rag.embed import HashEmbedder
from secure_rag.ingest import ingest

TEST_DB = "secure_rag_test"


@pytest.fixture(scope="session")
def settings(tmp_path_factory) -> Settings:
    return replace(Settings(), dbname=TEST_DB, embedder="hash", dev_mode=True,
                   keys_dir=tmp_path_factory.mktemp("keys"))


@pytest.fixture(scope="session")
def embedder():
    return HashEmbedder()


@pytest.fixture(scope="session")
def loaded(settings, embedder) -> Settings:
    """Fresh database: migrate, sync the directory, ingest the corpus."""
    try:
        admin = psycopg.connect(settings.with_db("postgres").url("admin"), autocommit=True, connect_timeout=3)
    except psycopg.OperationalError:
        pytest.skip("PostgreSQL is not running: start it with `make db-up`")
    with admin:
        admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(TEST_DB)))
    migrate(settings)
    sync(settings, settings.corpus_dir / "directory.toml")
    report = ingest(settings, embedder, log=lambda *_: None)
    assert not report.refused, report.refused
    return settings


@pytest.fixture(scope="session")
def db(loaded):
    database = Database(loaded, max_size=4)
    yield database
    database.close()


@pytest.fixture
def restore(loaded, embedder):
    """For tests that change permissions: put the directory and every document back afterwards."""
    yield
    sync(loaded, loaded.corpus_dir / "directory.toml")
    with connect(loaded, "ingest") as conn:
        conn.execute("UPDATE app.documents SET content_hash = 'stale'")
    ingest(loaded, embedder, log=lambda *_: None)


def visible_docs(db: Database, user: str) -> set[str]:
    with db.as_user(user) as conn:
        return {r[0] for r in conn.execute("SELECT DISTINCT document_id FROM app.chunks")}


def visible_sections(db: Database, user: str) -> set[tuple[str, str]]:
    with db.as_user(user) as conn:
        return set(conn.execute("SELECT DISTINCT document_id, section FROM app.chunks").fetchall())
