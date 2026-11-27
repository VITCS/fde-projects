# FDE Project 4: Row-Level Secure RAG Engine

A retrieval pipeline that enforces document-level RBAC **inside PostgreSQL**, so a junior
employee's query physically cannot retrieve executive M&A chunks: not through search,
not through a cache, not through prompt injection, not even through SQL injection.

> **What it proves:** you prevent catastrophic internal data leaks at the retrieval layer.

```
 JWT (IdP / Project 1) ─► verify: signature, iss, aud, exp ─► subject ONLY ("user:jordan")
                                                │
 rag_auth ── rls.open_session(subject) ─► groups from the DIRECTORY (nested, unexpired, active)
                                                │   random token, 30 s, stored as SHA-256
 rag_reader ─ BEGIN; set_config('rag.session', token, is_local => true)
              hybrid search SQL with NO permission logic in it
              └─ row-level security on every row: allow ∧ clearance ∧ ethical wall ∧ embargo
              audit row (subject stamped by the database) · COMMIT (token gone)
                                                │
 answer from ONLY the visible chunks · cache stamped with the user's fingerprint
```

## Quick start

Needs [uv](https://docs.astral.sh/uv/) and Docker.

```bash
make setup      # Python 3.12 + dependencies
make demo       # Postgres 17 + pgvector, roles, policies, directory, documents
make compare    # the same M&A question, asked as every employee
make redteam    # 620 attack probes across 8 users: must report 0 leaks
make test       # 72 tests, ~7 s
make bench      # RLS cost and the filtered-vector-search problem, on 20,000 chunks
make serve      # API + demo page on http://127.0.0.1:8000
```

No local Python? `make docker-demo` runs everything in containers.

## Measured

| | Result |
| --- | --- |
| Red team: 8 users × every forbidden section (title, heading, first sentence, prompt injection) | 620 probes, **0 leaks**, 0 policy mismatches |
| Utility: each user asks about every section they ARE allowed to see | 216/216 found in the top 5 |
| Mutation test: flip the ethical-wall policy from RESTRICTIVE to PERMISSIVE | 7 tests fail (the guard became a door) |
| Junior, deal-topic question, 20k chunks: plain HNSW index scan | **0 of 10** results (all neighbours forbidden) |
| Same, with pgvector 0.8 iterative scan | 10 of 10, recall 1.00, ~3 ms |
| Planner under RLS: default plan vs forced index | 7.1 ms (full scan) vs 0.65 ms (no-RLS baseline: 0.56 ms) |
| Policy helper called once per query vs once per row | 4 ms vs 63 ms (16×) |

## Layout

```
db/000_roles.sql        five roles, each with one job; none can bypass RLS
db/001_schema.sql       directory, sessions, documents, chunks (labels on every chunk), cache, audit
db/002_security.sql     session functions, label triggers, RLS policies, grants
corpus/directory.toml   the "identity provider": 8 people, 11 groups, nesting, expiry, an off-boarded user
corpus/docs/*.md        21 documents with security labels in front matter (and per section)
src/secure_rag/
  config.py             settings from environment variables
  db.py                 migrations, pools, Database.as_user(): the ONLY way to read content
  identity.py           JWT verification (subject only) + a local dev issuer
  corpus.py             label parsing that fails loudly, section-aware chunking
  directory.py          SCIM-style directory sync, grant/revoke/deactivate
  ingest.py             refuses unknown principals, deletes what the source deleted
  embed.py              local embeddings (bge-small via ONNX) + a test embedder
  search.py             hybrid dense + full-text with RRF, no permission logic at all
  answer.py             extractive answers (or any OpenAI-compatible local model)
  cache.py              per-fingerprint cache, re-checked on every hit
  service.py            the RAG flow; api.py the HTTP API; cli.py the commands
  selfcheck.py          refuses to start if the database posture could leak
  redteam.py            differential oracle + adversarial probes + canaries
scripts/benchmark.py    the measurements above
tests/                  72 tests: tokens, labels, SQL-injection escalation, API, red team
```

Part of the **FDE Academy** series.
