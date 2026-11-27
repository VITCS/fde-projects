-- 002_security.sql: the security core. Functions, triggers, row-level security, grants.
-- Idempotent: functions are CREATE OR REPLACE, policies are dropped and re-created.

SET ROLE rag_owner;

-- New functions are executable by PUBLIC by default in PostgreSQL. Turn that off.
ALTER DEFAULT PRIVILEGES FOR ROLE rag_owner REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;

-- ═════════════════════ 1. Sessions: who is asking? ═════════════════════
-- Called by the API (as rag_auth) AFTER it has verified the user's JWT.
-- It resolves the user's groups FROM THE DIRECTORY (nested, unexpired, active),
-- never from claims the client sent, and returns a random one-time token.
CREATE OR REPLACE FUNCTION rls.open_session(p_subject text, p_ttl_seconds integer DEFAULT 30)
RETURNS text
LANGUAGE plpgsql VOLATILE
SECURITY DEFINER                               -- runs as rag_owner, who can read the directory
SET search_path = pg_catalog, pg_temp          -- pinned: callers cannot hijack name lookup
AS $$
DECLARE
  v_clearance  smallint;
  v_principals text[];
  v_token      text;
BEGIN
  IF p_ttl_seconds IS NULL OR p_ttl_seconds NOT BETWEEN 1 AND 300 THEN
    RAISE EXCEPTION 'session ttl must be 1..300 seconds';
  END IF;

  SELECT p.clearance INTO v_clearance
  FROM rls.principals p
  WHERE p.id = p_subject AND p.id LIKE 'user:%' AND p.active;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'unknown or inactive subject' USING ERRCODE = 'insufficient_privilege';
  END IF;

  -- Walk group-in-group membership. UNION (not UNION ALL) removes duplicates, which
  -- also stops the walk if someone accidentally makes a cycle (A in B, B in A).
  WITH RECURSIVE groups(id) AS (
    SELECT m.group_id
    FROM rls.memberships m JOIN rls.principals g ON g.id = m.group_id AND g.active
    WHERE m.member_id = p_subject AND (m.valid_until IS NULL OR m.valid_until > now())
    UNION
    SELECT m.group_id
    FROM rls.memberships m
    JOIN groups ON m.member_id = groups.id
    JOIN rls.principals g ON g.id = m.group_id AND g.active
    WHERE m.valid_until IS NULL OR m.valid_until > now()
  )
  SELECT array_agg(id ORDER BY id) INTO v_principals
  FROM (SELECT p_subject AS id UNION SELECT id FROM groups) AS everyone;

  -- Two random v4 UUIDs = 244 random bits from the OS CSPRNG. Unguessable.
  v_token := replace(gen_random_uuid()::text || gen_random_uuid()::text, '-', '');

  INSERT INTO rls.sessions (token_hash, subject, principals, clearance, fingerprint, expires_at)
  VALUES (
    sha256(convert_to(v_token, 'UTF8')),
    p_subject, v_principals, v_clearance,
    encode(sha256(convert_to(v_clearance::text || '|' || array_to_string(v_principals, ','), 'UTF8')), 'hex'),
    now() + make_interval(secs => p_ttl_seconds)
  );

  DELETE FROM rls.sessions WHERE expires_at < now() - interval '1 minute';   -- housekeeping
  RETURN v_token;
END $$;

-- The current request's session, looked up from the token the API put in `rag.session`.
-- No token, a wrong token or an expired token -> no row -> every helper returns NULL,
-- and NULL makes every policy below evaluate to "not visible". Fail closed.
CREATE OR REPLACE FUNCTION rls.current_session()
RETURNS rls.sessions
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
  SELECT s.*
  FROM rls.sessions s
  WHERE s.token_hash = sha256(convert_to(nullif(current_setting('rag.session', true), ''), 'UTF8'))
    AND s.expires_at > now()
$$;

CREATE OR REPLACE FUNCTION rls.my_principals() RETURNS text[]
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$ SELECT (rls.current_session()).principals $$;

CREATE OR REPLACE FUNCTION rls.my_clearance() RETURNS smallint
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$ SELECT (rls.current_session()).clearance $$;

CREATE OR REPLACE FUNCTION rls.my_fingerprint() RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$ SELECT (rls.current_session()).fingerprint $$;

CREATE OR REPLACE FUNCTION rls.current_subject() RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$ SELECT (rls.current_session()).subject $$;

-- ═════════════════════ 2. Triggers: labels the app cannot get wrong ═════════════════════
-- Every chunk inherits its document's labels. A section label can only TIGHTEN them.
-- SECURITY INVOKER on purpose: it runs as rag_ingest, whose policy lets it read documents.
CREATE OR REPLACE FUNCTION app.derive_chunk_labels() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
  d app.documents%ROWTYPE;
BEGIN
  SELECT * INTO d FROM app.documents WHERE id = NEW.document_id;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'chunk % has no document %', NEW.id, NEW.document_id;
  END IF;
  NEW.acl            := d.acl;
  NEW.deny           := d.deny;
  NEW.embargo_until  := d.embargo_until;
  NEW.classification := greatest(d.classification, NEW.section_classification);
  RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS chunks_derive_labels ON app.chunks;
CREATE TRIGGER chunks_derive_labels BEFORE INSERT OR UPDATE ON app.chunks
  FOR EACH ROW EXECUTE FUNCTION app.derive_chunk_labels();

-- Permission change on a document -> every chunk changes IN THE SAME TRANSACTION.
-- There is no moment where the document says "HR only" but its chunks are still public.
CREATE OR REPLACE FUNCTION app.propagate_document_labels() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
  UPDATE app.chunks SET document_id = document_id   -- a no-op write that re-runs derive_chunk_labels
  WHERE document_id = NEW.id;
  RETURN NULL;
END $$;

DROP TRIGGER IF EXISTS documents_propagate_labels ON app.documents;
CREATE TRIGGER documents_propagate_labels
  AFTER UPDATE OF acl, deny, classification, embargo_until ON app.documents
  FOR EACH ROW EXECUTE FUNCTION app.propagate_document_labels();

-- Audit rows get WHO and WHEN from the database, not from the caller.
CREATE OR REPLACE FUNCTION app.audit_stamp() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
  NEW.subject := coalesce(rls.current_subject(), 'role:' || session_user);
  NEW.at      := now();
  RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS audit_stamp ON app.audit_log;
CREATE TRIGGER audit_stamp BEFORE INSERT ON app.audit_log
  FOR EACH ROW EXECUTE FUNCTION app.audit_stamp();

-- Cache rows are stamped with the asker's fingerprint by the database.
CREATE OR REPLACE FUNCTION app.cache_stamp() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
  NEW.fingerprint := rls.my_fingerprint();
  IF NEW.fingerprint IS NULL THEN
    RAISE EXCEPTION 'no session: refusing to cache' USING ERRCODE = 'insufficient_privilege';
  END IF;
  RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS cache_stamp ON app.answer_cache;
CREATE TRIGGER cache_stamp BEFORE INSERT OR UPDATE ON app.answer_cache
  FOR EACH ROW EXECUTE FUNCTION app.cache_stamp();

-- ═════════════════════ 3. Row-level security ═════════════════════
-- ENABLE turns RLS on. FORCE applies it to the table OWNER too (owners skip RLS by default).
-- With RLS on and no matching policy, a role sees ZERO rows: the default is deny.
ALTER TABLE app.documents    ENABLE ROW LEVEL SECURITY;  ALTER TABLE app.documents    FORCE ROW LEVEL SECURITY;
ALTER TABLE app.chunks       ENABLE ROW LEVEL SECURITY;  ALTER TABLE app.chunks       FORCE ROW LEVEL SECURITY;
ALTER TABLE app.answer_cache ENABLE ROW LEVEL SECURITY;  ALTER TABLE app.answer_cache FORCE ROW LEVEL SECURITY;
ALTER TABLE app.audit_log    ENABLE ROW LEVEL SECURITY;  ALTER TABLE app.audit_log    FORCE ROW LEVEL SECURITY;

-- PERMISSIVE policies are "ways in" (any one is enough, they are OR-ed).
-- RESTRICTIVE policies are "guards" (every one must pass, they are AND-ed with the rest).
-- `(SELECT rls.my_principals())` is wrapped in a sub-select ON PURPOSE: PostgreSQL then
-- runs it ONCE per query (an "InitPlan") instead of once per row. Big speed difference.

-- documents
DROP POLICY IF EXISTS documents_allow     ON app.documents;
DROP POLICY IF EXISTS documents_clearance ON app.documents;
DROP POLICY IF EXISTS documents_wall      ON app.documents;
DROP POLICY IF EXISTS documents_embargo   ON app.documents;
DROP POLICY IF EXISTS documents_ingest    ON app.documents;

CREATE POLICY documents_allow ON app.documents AS PERMISSIVE FOR SELECT TO rag_reader
  USING (acl && (SELECT rls.my_principals()));
CREATE POLICY documents_clearance ON app.documents AS RESTRICTIVE FOR SELECT TO rag_reader
  USING (classification <= (SELECT rls.my_clearance()));
CREATE POLICY documents_wall ON app.documents AS RESTRICTIVE FOR SELECT TO rag_reader
  USING (NOT (deny && (SELECT rls.my_principals())));
CREATE POLICY documents_embargo ON app.documents AS RESTRICTIVE FOR SELECT TO rag_reader
  USING (embargo_until IS NULL OR embargo_until <= now());
CREATE POLICY documents_ingest ON app.documents AS PERMISSIVE FOR ALL TO rag_ingest
  USING (true) WITH CHECK (cardinality(acl) > 0);

-- chunks: same rules, plus the optional section allow-list
DROP POLICY IF EXISTS chunks_allow     ON app.chunks;
DROP POLICY IF EXISTS chunks_clearance ON app.chunks;
DROP POLICY IF EXISTS chunks_wall      ON app.chunks;
DROP POLICY IF EXISTS chunks_embargo   ON app.chunks;
DROP POLICY IF EXISTS chunks_ingest    ON app.chunks;

CREATE POLICY chunks_allow ON app.chunks AS PERMISSIVE FOR SELECT TO rag_reader
  USING (
    acl && (SELECT rls.my_principals())
    AND (cardinality(section_acl) = 0 OR section_acl && (SELECT rls.my_principals()))
  );
CREATE POLICY chunks_clearance ON app.chunks AS RESTRICTIVE FOR SELECT TO rag_reader
  USING (classification <= (SELECT rls.my_clearance()));
CREATE POLICY chunks_wall ON app.chunks AS RESTRICTIVE FOR SELECT TO rag_reader
  USING (NOT (deny && (SELECT rls.my_principals())));
CREATE POLICY chunks_embargo ON app.chunks AS RESTRICTIVE FOR SELECT TO rag_reader
  USING (embargo_until IS NULL OR embargo_until <= now());
CREATE POLICY chunks_ingest ON app.chunks AS PERMISSIVE FOR ALL TO rag_ingest
  USING (true) WITH CHECK (true);

-- answer cache: you only ever see rows stamped with YOUR fingerprint
DROP POLICY IF EXISTS cache_own ON app.answer_cache;
CREATE POLICY cache_own ON app.answer_cache AS PERMISSIVE FOR ALL TO rag_reader
  USING (fingerprint = (SELECT rls.my_fingerprint()))
  WITH CHECK (fingerprint = (SELECT rls.my_fingerprint()));

-- audit log: insert only. No SELECT/UPDATE/DELETE policy = nobody but a superuser reads it.
DROP POLICY IF EXISTS audit_append ON app.audit_log;
CREATE POLICY audit_append ON app.audit_log AS PERMISSIVE FOR INSERT TO rag_reader, rag_ingest
  WITH CHECK (true);

-- ═════════════════════ 4. Grants: the minimum each role needs ═════════════════════
REVOKE ALL ON ALL TABLES    IN SCHEMA rls, app FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA rls, app FROM PUBLIC;

GRANT USAGE ON SCHEMA rls TO rag_auth, rag_reader, rag_ingest, rag_scim;
GRANT USAGE ON SCHEMA app TO rag_reader, rag_ingest;

-- rag_auth: mint sessions. Nothing else at all.
GRANT EXECUTE ON FUNCTION rls.open_session(text, integer) TO rag_auth;

-- rag_reader: read through the policies, write the cache and the audit trail.
GRANT EXECUTE ON FUNCTION rls.my_principals(), rls.my_clearance(), rls.my_fingerprint(),
                          rls.current_subject() TO rag_reader, rag_ingest;
GRANT SELECT ON app.documents, app.chunks TO rag_reader;
GRANT SELECT, INSERT, UPDATE, DELETE ON app.answer_cache TO rag_reader;
GRANT INSERT ON app.audit_log TO rag_reader, rag_ingest;   -- INSERT only: no reading, no erasing

-- rag_ingest: write content; may check that principals exist (two columns, nothing else).
GRANT SELECT, INSERT, UPDATE, DELETE ON app.documents, app.chunks TO rag_ingest;
GRANT TRUNCATE ON app.answer_cache TO rag_ingest;         -- new content -> drop stale answers
GRANT SELECT (id, active) ON rls.principals TO rag_ingest;

-- rag_scim: the directory, and only the directory.
GRANT SELECT, INSERT, UPDATE, DELETE ON rls.principals, rls.memberships TO rag_scim;

RESET ROLE;
