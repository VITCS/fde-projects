"""What does row-level security cost, and what breaks at scale?

Builds a separate database, `secure_rag_bench`, with 20,000 synthetic chunks:
  * 18,000 "internal" chunks spread over many topics (a junior engineer can see them),
  * 2,000 "restricted" deal chunks packed tightly around one topic (they cannot).
Then a junior asks a question right in the middle of the deal topic: the WORST case,
where almost every nearest neighbour is forbidden.

Measures:
  1. The planner trap: with policies on, PostgreSQL can't estimate how many rows survive
     and skips the vector index. Default plan vs forced index vs no RLS at all.
  2. The filtered-vector-search problem: an HNSW scan picks its candidates BEFORE RLS
     removes the invisible ones. How many results come back with and without
     pgvector's iterative scan, and are they the RIGHT ones (recall vs an exact scan)?
  3. Why policies wrap functions in a sub-select: once per query vs once per row.

Run: make bench   (about a minute; uses the Docker database)
"""

from __future__ import annotations

import statistics
import time
import uuid
from dataclasses import replace

import numpy as np
import psycopg
from pgvector.psycopg import register_vector
from psycopg import sql

from secure_rag.config import Settings
from secure_rag.db import Database, connect, migrate
from secure_rag.directory import sync

DB = "secure_rag_bench"
N_PUBLIC, N_SECRET, DIM, K = 18_000, 2_000, 384, 10
rng = np.random.default_rng(42)


def unit(v: np.ndarray) -> np.ndarray:
    return v / np.linalg.norm(v, axis=-1, keepdims=True)


def build(settings: Settings) -> np.ndarray:
    with psycopg.connect(settings.with_db("postgres").url("admin"), autocommit=True) as admin:
        admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(DB)))
    migrate(settings)
    sync(settings, settings.corpus_dir / "directory.toml")

    topics = unit(rng.normal(size=(200, DIM)))
    deal = topics[0]
    public = unit(topics[rng.integers(1, 200, N_PUBLIC)] + rng.normal(scale=0.35, size=(N_PUBLIC, DIM)) / DIM**0.5 * 4)
    near = unit(deal + rng.normal(scale=0.5, size=(300, DIM)) / DIM**0.5 * 4)   # a few visible chunks near the deal
    public[:300] = near
    secret = unit(deal + rng.normal(scale=0.25, size=(N_SECRET, DIM)) / DIM**0.5 * 4)

    with connect(settings, "admin", autocommit=True) as conn:
        register_vector(conn)
        conn.execute("""INSERT INTO app.documents (id, title, source_uri, owner, classification, acl, content_hash)
                        VALUES ('bench-internal', 'Internal', 'x', 'x', 1, '{group:employees}', 'x'),
                               ('bench-deal', 'Deal', 'x', 'x', 3, '{group:deal-falcon}', 'x')""")
        conn.execute("DROP INDEX app.chunks_embedding_hnsw")   # bulk load first, build the index once
        with conn.cursor().copy("COPY app.chunks (id, document_id, ordinal, section, content, embedding) "
                                "FROM STDIN WITH (FORMAT BINARY)") as copy:
            copy.set_types(["uuid", "text", "int4", "text", "text", "vector"])
            for i, v in enumerate(public):
                copy.write_row((uuid.uuid4(), "bench-internal", i, "s", f"internal note {i}", v))
            for i, v in enumerate(secret):
                copy.write_row((uuid.uuid4(), "bench-deal", i, "s", f"deal note {i}", v))
        t = time.perf_counter()
        conn.execute("SET maintenance_work_mem = '256MB'")
        conn.execute("CREATE INDEX chunks_embedding_hnsw ON app.chunks USING hnsw (embedding vector_cosine_ops)")
        print(f"built HNSW over {N_PUBLIC + N_SECRET:,} chunks in {time.perf_counter() - t:.1f}s")
        conn.execute("ANALYZE app.chunks")
    return unit(deal + rng.normal(scale=0.1, size=DIM) / DIM**0.5)


DENSE = "SELECT id FROM app.chunks ORDER BY embedding <=> %s LIMIT %s"


def timed(conn, query, params, runs=30) -> tuple[list, float]:
    rows, times = None, []
    for _ in range(runs):
        t = time.perf_counter()
        # prepare=False: psycopg auto-prepares a query after 5 runs and PostgreSQL may then
        # reuse a cached plan made under OTHER settings. Plan fresh every time to compare fairly.
        rows = conn.execute(query, params, prepare=False).fetchall()
        times.append((time.perf_counter() - t) * 1000)
    return rows, statistics.median(times)


def main() -> None:
    settings = replace(Settings(), dbname=DB)
    q = build(settings)
    db = Database(settings, max_size=2)

    print("\n1. The planner trap: policies hide the row count, so the vector index is skipped")
    for user in ("user:sam", "user:jordan"):
        with db.as_user(user) as conn:
            plan = " ".join(r[0] for r in conn.execute("EXPLAIN " + DENSE, (q, K)))
            _, default_ms = timed(conn, DENSE, (q, K))
            conn.execute("SET LOCAL enable_seqscan = off")
            conn.execute("SET LOCAL hnsw.iterative_scan = relaxed_order")
            _, forced_ms = timed(conn, DENSE, (q, K))
        scan = "Seq Scan" if "Seq Scan" in plan else "Index Scan"
        print(f"   {user:12} planner default: {scan:10} {default_ms:6.2f}ms | HNSW forced: {forced_ms:5.2f}ms")
    with connect(settings, "ingest") as conn:   # policy `true`: nothing to mis-estimate
        _, raw_ms = timed(conn, DENSE, (q, K), runs=100)
        conn.rollback()
    print(f"   {'no RLS':12} (rag_ingest, for comparison)          HNSW:        {raw_ms:5.2f}ms")

    print("\n2. Junior engineer, question in the middle of the deal topic, k=10")
    with db.as_user("user:jordan") as conn:
        truth, exact_ms = timed(conn, DENSE, (q, K), runs=5)   # planner default = exact full scan
    truth_ids = {r[0] for r in truth}
    print(f"   {'mode':44} {'rows':>4} {'recall':>7} {'median':>9}")
    print(f"   {'exact (sequential scan)':44} {len(truth):>4} {1.0:>7.2f} {exact_ms:>7.2f}ms")
    for mode, ef in (("off", 40), ("off", 200), ("relaxed_order", 40)):
        with db.as_user("user:jordan") as conn:
            conn.execute("SET LOCAL enable_seqscan = off")
            conn.execute("SELECT set_config('hnsw.iterative_scan', %s, true)", (mode,))
            conn.execute("SELECT set_config('hnsw.ef_search', %s, true)", (str(ef),))
            rows, ms = timed(conn, DENSE, (q, K))
        recall = len({r[0] for r in rows} & truth_ids) / K
        label = f"HNSW iterative_scan={mode}, ef_search={ef}"
        print(f"   {label:44} {len(rows):>4} {recall:>7.2f} {ms:>7.2f}ms")

    print("\n3. Same visibility rule, function called once per query vs once per row (20,000 rows)")
    with connect(settings, "admin", autocommit=True) as conn:
        conn.execute("""CREATE OR REPLACE FUNCTION public.bench_principals() RETURNS text[]
                        LANGUAGE sql VOLATILE AS
                        $$ SELECT array_agg(id) FROM rls.principals WHERE id IN ('user:jordan', 'group:employees') $$""")
        conn.execute("GRANT EXECUTE ON FUNCTION public.bench_principals() TO rag_ingest")
        conn.execute("GRANT SELECT ON rls.principals TO rag_ingest")
    with connect(settings, "ingest") as conn:
        _, once = timed(conn, "SELECT count(*) FROM app.chunks WHERE acl && (SELECT public.bench_principals())", None, 10)
        _, per_row = timed(conn, "SELECT count(*) FROM app.chunks WHERE acl && public.bench_principals()", None, 10)
        conn.rollback()
    print(f"   wrapped in (SELECT ...), one InitPlan: {once:7.1f}ms")
    print(f"   called directly, once per row        : {per_row:7.1f}ms  ({per_row / once:.0f}x slower)")
    db.close()


if __name__ == "__main__":
    main()
