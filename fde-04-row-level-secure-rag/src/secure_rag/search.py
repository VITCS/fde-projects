"""Hybrid retrieval: vector similarity + full-text, fused with Reciprocal Rank Fusion.

Read the SQL below carefully and notice what is MISSING: there is no `WHERE acl`,
no `user_id`, no permission check of any kind. This code could not leak if it tried.
Row-level security filters `app.chunks` and `app.documents` underneath every query,
including inside the CTEs, the joins and the index scans.

Two knobs here are about SPEED and QUALITY under RLS, not about access:

  1. The planner cannot estimate the policy filter (its inputs are only known at run
     time), so it guesses that ~1 row survives, decides a full scan + sort is cheapest,
     and silently ignores the vector index. Fine for 50 chunks; a disaster for millions.
     We switch sequential scans off for this one transaction to keep the index in play
     (and JIT too: see the comment in search()).
  2. An HNSW index returns the nearest ~ef_search candidates FIRST and RLS removes the
     ones you can't see AFTERWARDS. For a junior employee most neighbours of an
     M&A-flavoured question are invisible, so a plain index scan can hand back too few
     results. pgvector 0.8's iterative scan keeps walking the graph until enough rows
     survive the filter.
`make bench` measures both on 20,000 chunks.
"""

from __future__ import annotations

from dataclasses import dataclass

import psycopg

RRF_K = 60   # the standard constant from the RRF paper (Cormack et al., 2009)

HYBRID_SQL = """
WITH dense AS MATERIALIZED (
    SELECT id, embedding <=> %(qvec)s AS distance
    FROM app.chunks
    ORDER BY embedding <=> %(qvec)s
    LIMIT %(pool)s
),
dense_ranked AS (
    -- Nearest-neighbour search ALWAYS returns something, even for nonsense questions.
    -- Drop candidates that are too far away to be relevant (threshold measured per model).
    SELECT id, row_number() OVER (ORDER BY distance) AS r FROM dense WHERE distance <= %(max_distance)s
),
query AS (
    -- plainto_tsquery ANDs every word; a question rarely contains ALL words of a passage.
    -- Rewriting & -> | makes it "any of these words", and ts_rank_cd still prefers more matches.
    SELECT replace(plainto_tsquery('english', %(qtext)s)::text, '&', '|')::tsquery AS q
),
sparse AS (
    SELECT c.id, row_number() OVER (ORDER BY ts_rank_cd(c.tsv, query.q) DESC) AS r
    FROM app.chunks c, query
    WHERE c.tsv @@ query.q
    ORDER BY ts_rank_cd(c.tsv, query.q) DESC
    LIMIT %(pool)s
),
fused AS (
    SELECT ids.id, dr.r AS dense_rank, s.r AS sparse_rank,
           %(wd)s * COALESCE(1.0 / (%(rrf_k)s + dr.r), 0)
         + %(ws)s * COALESCE(1.0 / (%(rrf_k)s + s.r), 0) AS score
    FROM (SELECT id FROM dense_ranked UNION SELECT id FROM sparse) ids
    LEFT JOIN dense_ranked dr ON dr.id = ids.id
    LEFT JOIN sparse s ON s.id = ids.id
)
SELECT c.id, c.document_id, d.title, c.section, c.content, c.classification,
       f.score, f.dense_rank, f.sparse_rank
FROM fused f
JOIN app.chunks c ON c.id = f.id
JOIN app.documents d ON d.id = c.document_id
WHERE f.score > 0
ORDER BY f.score DESC, c.id
LIMIT %(k)s
"""

MODES = {"hybrid": (1.0, 1.0), "dense": (1.0, 0.0), "sparse": (0.0, 1.0)}


@dataclass
class Hit:
    chunk_id: str
    document_id: str
    title: str
    section: str | None
    content: str
    classification: int
    score: float
    dense_rank: int | None
    sparse_rank: int | None


def search(conn: psycopg.Connection, qvec, qtext: str, k: int = 5, mode: str = "hybrid",
           iterative: bool = True, max_distance: float = 2.0) -> list[Hit]:
    """`conn` must come from Database.as_user(): the session decides what is visible."""
    wd, ws = MODES[mode]
    pool = max(20, k * 4)   # candidates per retriever before fusion
    # All settings are LOCAL: they end with the transaction, like the session token.
    conn.execute("SELECT set_config('enable_seqscan', 'off', true)")
    # Disabling seq scans adds a huge "disabled" cost to the plan estimate, which crosses
    # jit_above_cost, so PostgreSQL would JIT-compile every 2 ms query (~200 ms each). Off.
    conn.execute("SELECT set_config('jit', 'off', true)")
    conn.execute("SELECT set_config('hnsw.ef_search', %s, true)", (str(max(40, pool)),))
    conn.execute("SELECT set_config('hnsw.iterative_scan', %s, true)", ("relaxed_order" if iterative else "off",))
    rows = conn.execute(HYBRID_SQL, {"qvec": qvec, "qtext": qtext, "pool": pool, "k": k,
                                     "wd": wd, "ws": ws, "rrf_k": RRF_K,
                                     "max_distance": max_distance}).fetchall()
    return [Hit(str(r[0]), r[1], r[2], r[3], r[4], r[5], float(r[6]), r[7], r[8]) for r in rows]
