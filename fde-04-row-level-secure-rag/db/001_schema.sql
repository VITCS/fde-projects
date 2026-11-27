-- 001_schema.sql: tables and indexes. Idempotent: safe to run again.
-- Two schemas keep "who you are" apart from "what you can read":
--   rls  directory (users, groups, memberships) + per-request sessions. Never granted to the API.
--   app  documents, chunks, answer cache, audit log. Every table has row-level security.

CREATE EXTENSION IF NOT EXISTS vector;               -- pgvector: the vector type + HNSW index

CREATE SCHEMA IF NOT EXISTS rls AUTHORIZATION rag_owner;
CREATE SCHEMA IF NOT EXISTS app AUTHORIZATION rag_owner;
REVOKE ALL ON SCHEMA rls, app FROM PUBLIC;

SET ROLE rag_owner;   -- everything below is OWNED by rag_owner (who never logs in)

-- ── Directory: synced from the identity provider (SCIM / LDAP / Project 1's broker) ──
CREATE TABLE IF NOT EXISTS rls.principals (
  id           text PRIMARY KEY
               CHECK (id ~ '^(user|group):[a-z0-9][a-z0-9._-]*$'),   -- "user:jordan", "group:hr"
  display_name text NOT NULL,
  clearance    smallint CHECK (clearance BETWEEN 0 AND 3),          -- users only (see levels below)
  active       boolean NOT NULL DEFAULT true,                       -- false = off-boarded, instantly
  attributes   jsonb NOT NULL DEFAULT '{}',                          -- title, department, ...
  CHECK ((id LIKE 'user:%') = (clearance IS NOT NULL))
);

CREATE TABLE IF NOT EXISTS rls.memberships (
  group_id    text NOT NULL REFERENCES rls.principals(id) ON DELETE CASCADE CHECK (group_id LIKE 'group:%'),
  member_id   text NOT NULL REFERENCES rls.principals(id) ON DELETE CASCADE,   -- a user OR a group
  valid_until timestamptz,                                             -- NULL = no expiry
  PRIMARY KEY (group_id, member_id),
  CHECK (group_id <> member_id)
);
CREATE INDEX IF NOT EXISTS memberships_member ON rls.memberships (member_id);

-- One row per API request. The token itself is only ever in the API's memory;
-- we store its SHA-256, so a stolen copy of this table is useless.
CREATE TABLE IF NOT EXISTS rls.sessions (
  token_hash  bytea PRIMARY KEY,
  subject     text NOT NULL,
  principals  text[] NOT NULL,        -- the user + every group they are in (nested, unexpired)
  clearance   smallint NOT NULL,
  fingerprint text NOT NULL,          -- hash of (clearance, principals): "what this person may see"
  created_at  timestamptz NOT NULL DEFAULT now(),
  expires_at  timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_expiry ON rls.sessions (expires_at);

-- ── Content ──
-- Classification levels: 0 public · 1 internal · 2 confidential · 3 restricted
CREATE TABLE IF NOT EXISTS app.documents (
  id             text PRIMARY KEY CHECK (id ~ '^[a-z0-9][a-z0-9-]*$'),
  title          text NOT NULL,
  source_uri     text NOT NULL,
  owner          text NOT NULL,
  classification smallint NOT NULL CHECK (classification BETWEEN 0 AND 3),
  acl            text[] NOT NULL CHECK (cardinality(acl) > 0),   -- allow: ANY of these principals
  deny           text[] NOT NULL DEFAULT '{}',                   -- ethical walls: deny beats allow
  embargo_until  timestamptz,                                    -- hidden from everyone until then
  content_hash   text NOT NULL,
  updated_at     timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS app.chunks (
  id                     uuid PRIMARY KEY,
  document_id            text NOT NULL REFERENCES app.documents(id) ON DELETE CASCADE,
  ordinal                int NOT NULL,
  section                text,
  content                text NOT NULL,
  -- Security labels live ON THE CHUNK, so the policy needs no join and indexes can help.
  -- They are COPIED FROM THE DOCUMENT by a trigger (002_security.sql): ingest code
  -- cannot forget them or get them wrong. A section may only make them STRICTER.
  section_classification smallint NOT NULL DEFAULT 0 CHECK (section_classification BETWEEN 0 AND 3),
  section_acl            text[] NOT NULL DEFAULT '{}',   -- extra allow-list for this section ('{}' = none)
  classification         smallint NOT NULL,              -- = greatest(document, section)
  acl                    text[] NOT NULL CHECK (cardinality(acl) > 0),
  deny                   text[] NOT NULL DEFAULT '{}',
  embargo_until          timestamptz,
  embedding              vector(384) NOT NULL,
  tsv                    tsvector GENERATED ALWAYS AS
                           (to_tsvector('english', coalesce(section, '') || ' ' || content)) STORED,
  UNIQUE (document_id, ordinal)
);
CREATE INDEX IF NOT EXISTS chunks_embedding_hnsw ON app.chunks USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS chunks_tsv ON app.chunks USING gin (tsv);
CREATE INDEX IF NOT EXISTS chunks_acl ON app.chunks USING gin (acl);
CREATE INDEX IF NOT EXISTS chunks_document ON app.chunks (document_id);

-- Answers are cached PER FINGERPRINT. RLS (002) makes other people's rows invisible,
-- so the app cannot serve the CFO's cached answer to an intern even if its cache key is wrong.
CREATE TABLE IF NOT EXISTS app.answer_cache (
  cache_key   text NOT NULL,
  fingerprint text NOT NULL,           -- filled in by the database from the session, not by the app
  answer      jsonb NOT NULL,
  chunk_ids   uuid[] NOT NULL,
  created_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (cache_key, fingerprint)
);

-- Append-only evidence: who asked, and exactly which chunks they were shown.
CREATE TABLE IF NOT EXISTS app.audit_log (
  id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  at           timestamptz NOT NULL DEFAULT now(),
  subject      text NOT NULL,          -- forced from the session by a trigger: cannot be spoofed
  action       text NOT NULL,
  query_sha256 text,                   -- a hash, not the text: questions can be sensitive too
  chunk_ids    uuid[] NOT NULL DEFAULT '{}',
  detail       jsonb NOT NULL DEFAULT '{}'
);

RESET ROLE;
