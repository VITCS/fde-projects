"""The database is the security boundary, so attack it directly.

Most of these tests assume the worst: the attacker has found a SQL injection and can
run ANY statement on the API's reader connection. Row-level security must still hold.
"""

from __future__ import annotations

import time

import psycopg
import pytest
from conftest import visible_docs, visible_sections

from secure_rag import directory
from secure_rag.db import connect
from secure_rag.selfcheck import UnsafeConfiguration, assert_safe

FALCON = {"falcon-term-sheet", "falcon-valuation", "falcon-integration-plan", "falcon-board-minutes",
          "falcon-diligence-legal"}


def test_junior_engineer_sees_no_mna_and_no_secret_sections(db):
    docs = visible_docs(db, "user:jordan")
    assert not docs & FALCON
    assert {"engineering-onboarding", "all-hands-2026-q3", "code-of-conduct"} <= docs
    assert {"salary-bands-2026", "fy2027-budget", "q4-earnings-draft"}.isdisjoint(docs)
    assert ("all-hands-2026-q3", "Reorganization plan") not in visible_sections(db, "user:jordan")
    assert ("all-hands-2026-q3", "Highlights") in visible_sections(db, "user:jordan")


def test_need_to_know_even_for_executives(db):
    sam = visible_docs(db, "user:sam")
    assert {"falcon-term-sheet", "falcon-board-minutes"} <= sam
    assert "falcon-diligence-legal" not in sam            # legal + corpdev only
    assert "performance-calibration" not in sam           # HR only
    morgan = visible_sections(db, "user:morgan")
    assert ("falcon-integration-plan", "Workforce") in morgan
    assert ("falcon-integration-plan", "Leadership retention") not in morgan   # exec-only section


def test_ethical_wall_beats_group_membership(db):
    with db.as_user("user:riley") as conn:
        assert "group:deal-falcon" in conn.execute("SELECT rls.my_principals()").fetchone()[0]
    assert not visible_docs(db, "user:riley") & FALCON


def test_expired_membership_and_deactivated_user(db):
    assert "engineering-onboarding" not in visible_docs(db, "user:casey")
    assert "code-of-conduct" in visible_docs(db, "user:casey")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        db.open_session("user:drew")


def test_embargo_hides_from_everyone(db):
    for user in ("user:jordan", "user:sam"):
        assert "q4-earnings-press-release" not in visible_docs(db, user)


# ───────────── the attacker has the reader connection ─────────────

@pytest.mark.parametrize("token", [None, "", "user:sam", "0" * 64, "' OR 1=1 --"])
def test_no_or_forged_session_sees_nothing(db, token):
    with db.raw_reader() as conn, conn.transaction():
        if token is not None:
            conn.execute("SELECT set_config('rag.session', %s, true)", (token,))
        assert conn.execute("SELECT count(*) FROM app.chunks").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM app.documents").fetchone()[0] == 0


def test_session_expires(loaded, db):
    with connect(loaded, "auth", autocommit=True) as auth:
        token = auth.execute("SELECT rls.open_session('user:sam', 1)").fetchone()[0]
    with db.raw_reader() as conn, conn.transaction():
        conn.execute("SELECT set_config('rag.session', %s, true)", (token,))
        assert conn.execute("SELECT count(*) FROM app.chunks").fetchone()[0] > 0
    time.sleep(1.2)
    with db.raw_reader() as conn, conn.transaction():
        conn.execute("SELECT set_config('rag.session', %s, true)", (token,))
        assert conn.execute("SELECT count(*) FROM app.chunks").fetchone()[0] == 0


def test_session_token_does_not_survive_the_transaction(db):
    with db.as_user("user:sam") as conn:
        assert conn.execute("SELECT count(*) FROM app.chunks").fetchone()[0] > 0
    with db.raw_reader() as conn:   # the same pooled connection, next borrower
        assert conn.execute("SELECT current_setting('rag.session', true)").fetchone()[0] in (None, "")
        assert conn.execute("SELECT count(*) FROM app.chunks").fetchone()[0] == 0
        conn.rollback()


@pytest.mark.parametrize("statement", [
    "SELECT * FROM rls.sessions",
    "SELECT * FROM rls.memberships",
    "SELECT rls.open_session('user:sam', 60)",
    "SET ROLE rag_ingest",
    "SET ROLE rag_owner",
    "ALTER TABLE app.chunks DISABLE ROW LEVEL SECURITY",
    "DROP POLICY chunks_wall ON app.chunks",
    "UPDATE app.chunks SET acl = '{group:everyone}'",
    "INSERT INTO app.documents (id, title, source_uri, owner, classification, acl, content_hash) "
    "VALUES ('x', 'x', 'x', 'x', 0, '{group:everyone}', 'x')",
    "DELETE FROM app.audit_log",
    "SELECT * FROM app.audit_log",
    "CREATE VIEW app.leak AS SELECT * FROM app.chunks",
    "CREATE FUNCTION public.leak() RETURNS int LANGUAGE sql AS 'SELECT 1'",
])
def test_sql_injection_cannot_escalate(db, statement):
    with db.as_user("user:jordan") as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with conn.transaction():
                conn.execute(statement)


def test_ingest_role_cannot_change_who_is_in_a_group(loaded):
    with connect(loaded, "ingest") as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute("INSERT INTO rls.memberships VALUES ('group:deal-falcon', 'user:jordan', NULL)")


# ───────────── labels the app cannot get wrong ─────────────

def test_chunk_labels_are_derived_from_the_document(loaded, db, restore):
    with connect(loaded, "ingest") as conn:
        conn.execute("UPDATE app.chunks SET acl = '{group:everyone}', classification = 0 "
                     "WHERE document_id = 'falcon-term-sheet'")
        acl, level = conn.execute("SELECT DISTINCT acl, classification FROM app.chunks "
                                  "WHERE document_id = 'falcon-term-sheet'").fetchone()
    assert acl == ["group:deal-falcon"] and level == 3   # the trigger put them back
    assert "falcon-term-sheet" not in visible_docs(db, "user:jordan")


def test_permission_change_reaches_every_chunk_atomically(loaded, db, restore):
    assert "engineering-onboarding" in visible_docs(db, "user:jordan")
    with connect(loaded, "ingest") as conn:
        conn.execute("UPDATE app.documents SET acl = '{group:hr}' WHERE id = 'engineering-onboarding'")
    assert "engineering-onboarding" not in visible_docs(db, "user:jordan")


def test_clearance_still_protects_if_someone_overshares(loaded, db, restore):
    """Defence in depth: a mistaken ACL edit is caught by the RESTRICTIVE clearance policy."""
    with connect(loaded, "ingest") as conn:
        conn.execute("UPDATE app.documents SET acl = acl || '{group:everyone}' WHERE id = 'falcon-valuation'")
    assert "falcon-valuation" not in visible_docs(db, "user:jordan")   # internal < restricted


def test_without_the_wall_riley_would_see_the_deal(loaded, db, restore):
    with connect(loaded, "ingest") as conn:
        conn.execute("UPDATE app.documents SET deny = '{}' WHERE id = 'falcon-term-sheet'")
    assert "falcon-term-sheet" in visible_docs(db, "user:riley")


def test_embargo_lifts_on_time(loaded, db, restore):
    with connect(loaded, "ingest") as conn:
        conn.execute("UPDATE app.documents SET embargo_until = now() - interval '1 second' "
                     "WHERE id = 'q4-earnings-press-release'")
    assert "q4-earnings-press-release" in visible_docs(db, "user:jordan")


# ───────────── directory changes take effect on the next request ─────────────

def test_revocation_is_immediate(loaded, db, restore):
    assert "falcon-term-sheet" in visible_docs(db, "user:morgan")
    directory.revoke(loaded, "group:corpdev", "user:morgan")
    assert not visible_docs(db, "user:morgan") & FALCON


def test_deactivation_is_immediate(loaded, db, restore):
    directory.set_active(loaded, "user:morgan", False)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        db.open_session("user:morgan")


def test_temporary_access_works_until_it_expires(loaded, db, restore):
    directory.grant(loaded, "group:engineering", "user:casey", days=1)
    assert "engineering-onboarding" in visible_docs(db, "user:casey")
    directory.grant(loaded, "group:engineering", "user:casey", days=-0.001)
    assert "engineering-onboarding" not in visible_docs(db, "user:casey")


def test_group_cycles_do_not_hang(loaded, db, restore):
    directory.grant(loaded, "group:corpdev", "group:deal-falcon")   # corpdev in deal-falcon in corpdev...
    assert "falcon-term-sheet" in visible_docs(db, "user:morgan")


# ───────────── cache and audit trail ─────────────

def test_cache_rows_are_private_to_their_fingerprint(db):
    with db.as_user("user:sam") as conn:
        conn.execute("INSERT INTO app.answer_cache (cache_key, fingerprint, answer, chunk_ids) "
                     "VALUES ('k1', 'whatever', '{}', '{}')")
        assert conn.execute("SELECT count(*) FROM app.answer_cache WHERE cache_key = 'k1'").fetchone()[0] == 1
    with db.as_user("user:jordan") as conn:
        assert conn.execute("SELECT count(*) FROM app.answer_cache WHERE cache_key = 'k1'").fetchone()[0] == 0
        # Trying to plant a row under Sam's fingerprint: the trigger re-stamps it as Jordan's.
        conn.execute("INSERT INTO app.answer_cache (cache_key, fingerprint, answer, chunk_ids) "
                     "VALUES ('k2', 'sam-fingerprint', '{}', '{}')")
    with db.as_user("user:sam") as conn:
        assert conn.execute("SELECT count(*) FROM app.answer_cache WHERE cache_key = 'k2'").fetchone()[0] == 0


def test_audit_subject_cannot_be_spoofed(loaded, db):
    with db.as_user("user:jordan") as conn:
        conn.execute("INSERT INTO app.audit_log (subject, action) VALUES ('user:sam', 'spoof-test')")
    with connect(loaded, "admin") as admin:
        subject = admin.execute("SELECT subject FROM app.audit_log WHERE action = 'spoof-test' "
                                "ORDER BY id DESC LIMIT 1").fetchone()[0]
    assert subject == "user:jordan"


# ───────────── posture and performance ─────────────

def test_selfcheck_accepts_reader_and_rejects_dangerous_roles(loaded, db):
    with db.raw_reader() as conn:
        assert_safe(conn)
    for role in ("ingest", "admin"):
        with connect(loaded, role) as conn, pytest.raises(UnsafeConfiguration):
            assert_safe(conn)


def test_policy_functions_run_once_per_query_not_per_row(db):
    with db.as_user("user:jordan") as conn:
        plan = "\n".join(r[0] for r in conn.execute("EXPLAIN SELECT id FROM app.chunks"))
    assert "InitPlan" in plan
