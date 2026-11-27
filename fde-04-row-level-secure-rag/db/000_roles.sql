-- 000_roles.sql: the cast of database roles. Run as a superuser (by `secure-rag migrate`).
--
-- Separation of duties: each role can do ONE job, so a bug or a stolen password in
-- one place cannot turn into "read everything".
--
--   rag_owner   owns the tables and the security functions. NOLOGIN: nobody connects as it.
--   rag_auth    can ONLY call rls.open_session(): turns a verified user into a session token.
--   rag_reader  the API's query role. Sees rows only through row-level security policies.
--   rag_ingest  writes documents and chunks. Cannot touch users, groups or sessions.
--   rag_scim    writes the directory (users, groups, memberships). Cannot touch documents.
--
-- None of them is a superuser, none can bypass RLS, none can create roles or databases.
-- Passwords are set by the migrate command from environment variables, never stored here.

DO $$
DECLARE
  r text;
BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'rag_owner') THEN
    CREATE ROLE rag_owner NOLOGIN;
  END IF;
  FOREACH r IN ARRAY ARRAY['rag_auth', 'rag_reader', 'rag_ingest', 'rag_scim'] LOOP
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('CREATE ROLE %I LOGIN', r);
    END IF;
  END LOOP;
END $$;

-- Re-assert the safe attributes every time, in case someone "temporarily" changed them.
ALTER ROLE rag_owner  NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
ALTER ROLE rag_auth   LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOINHERIT CONNECTION LIMIT 50;
ALTER ROLE rag_reader LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOINHERIT CONNECTION LIMIT 50;
ALTER ROLE rag_ingest LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOINHERIT CONNECTION LIMIT 10;
ALTER ROLE rag_scim   LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOINHERIT CONNECTION LIMIT 5;

-- A runaway query should not hold locks or connections forever.
ALTER ROLE rag_reader SET statement_timeout = '5s';
ALTER ROLE rag_reader SET idle_in_transaction_session_timeout = '10s';
