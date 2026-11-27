"""Posture check: refuse to start if the database setup could leak.

RLS has famous foot-guns. Any ONE of these silently turns every policy off:
  * connecting as a superuser, or as a role with BYPASSRLS,
  * connecting as the table OWNER while RLS is not FORCEd,
  * a view without security_invoker (views run with their owner's rights),
  * a new table someone added without ENABLE ROW LEVEL SECURITY.
So the API checks all of them at startup, with its own credentials, and exits if any
fails. A misconfiguration becomes a crash on deploy instead of a breach in production.
"""

from __future__ import annotations

import psycopg

CHECKS: list[tuple[str, str, object]] = [
    ("not a superuser and cannot bypass RLS",
     "SELECT NOT rolsuper AND NOT rolbypassrls FROM pg_roles WHERE rolname = current_user", True),
    ("owns no tables in app/rls (owners skip RLS unless FORCEd)",
     "SELECT count(*) = 0 FROM pg_tables WHERE schemaname IN ('app', 'rls') AND tableowner = current_user", True),
    ("every app table has RLS enabled AND forced",
     """SELECT count(*) = 0 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'app' AND c.relkind IN ('r', 'p') AND NOT (c.relrowsecurity AND c.relforcerowsecurity)""",
     True),
    ("no app view runs with its owner's rights",
     """SELECT count(*) = 0 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'app' AND c.relkind IN ('v', 'm')
          AND NOT coalesce('security_invoker=true' = ANY(c.reloptions), false)""", True),
    ("is not a member of any other rag role",
     """SELECT count(*) = 0 FROM pg_roles r
        WHERE r.rolname LIKE 'rag\\_%' AND r.rolname <> current_user AND pg_has_role(current_user, r.oid, 'MEMBER')""",
     True),
    ("cannot mint sessions", "SELECT NOT has_function_privilege('rls.open_session(text, integer)', 'EXECUTE')", True),
    ("cannot read the session or directory tables",
     "SELECT NOT has_table_privilege('rls.sessions', 'SELECT') AND NOT has_table_privilege('rls.memberships', 'SELECT')",
     True),
    ("sees zero chunks without a session (fail closed)", "SELECT count(*) = 0 FROM app.chunks", True),
    ("sees zero documents without a session (fail closed)", "SELECT count(*) = 0 FROM app.documents", True),
]


def run_checks(conn: psycopg.Connection) -> list[tuple[str, bool, str]]:
    results = []
    for name, query, expected in CHECKS:
        try:
            with conn.transaction():
                value = conn.execute(query).fetchone()[0]
            results.append((name, value == expected, ""))
        except psycopg.Error as e:
            results.append((name, False, f"{type(e).__name__}: {e}".strip()))
    return results


class UnsafeConfiguration(RuntimeError):
    pass


def assert_safe(conn: psycopg.Connection) -> None:
    failed = [f"{name} {detail}".strip() for name, ok, detail in run_checks(conn) if not ok]
    if failed:
        raise UnsafeConfiguration("refusing to start, unsafe database posture:\n  - " + "\n  - ".join(failed))
