"""Command line: `secure-rag <command>`. Run `secure-rag -h` for the list."""

from __future__ import annotations

import argparse
import json
import os
import sys
import textwrap

import psycopg

from .config import LEVEL_NAMES, Settings


def _settings() -> Settings:
    return Settings()


def cmd_migrate(args) -> None:
    from .db import migrate

    migrate(_settings())
    print("migrated: roles, schema, row-level security policies")


def cmd_directory(args) -> None:
    from . import directory

    s = _settings()
    if args.action == "sync":
        print(directory.sync(s, s.corpus_dir / "directory.toml"))
    elif args.action == "grant":
        directory.grant(s, args.group, args.member, args.days)
        print(f"granted {args.member} -> {args.group}" + (f" for {args.days} days" if args.days else ""))
    elif args.action == "revoke":
        print(f"removed {directory.revoke(s, args.group, args.member)} membership(s)")
    elif args.action in ("deactivate", "activate"):
        print(f"updated {directory.set_active(s, args.group, args.action == 'activate')} principal(s)")


def cmd_ingest(args) -> None:
    from .embed import make_embedder
    from .ingest import ingest

    s = _settings()
    r = ingest(s, make_embedder(s))
    print(f"indexed {len(r.indexed)} documents ({r.chunks} chunks), unchanged {r.unchanged}, "
          f"deleted {len(r.deleted)}, refused {len(r.refused)}")
    for doc, why in r.refused.items():
        print(f"  refused {doc}: {why}")
    if r.refused:
        sys.exit(1)


def cmd_token(args) -> None:
    from .identity import DevIssuer

    print(DevIssuer(_settings()).mint(args.user, ttl=args.ttl))


def _service():
    from .db import Database
    from .embed import make_embedder
    from .service import RagService

    s = _settings()
    return RagService(s, Database(s, max_size=2), make_embedder(s))


def cmd_ask(args) -> None:
    svc = _service()
    try:
        r = svc.ask(f"user:{args.user}", args.question, k=args.k, mode=args.mode, use_cache=not args.no_cache)
    except psycopg.errors.InsufficientPrivilege:
        sys.exit(f"user:{args.user} is unknown or deactivated: no session")
    finally:
        svc.db.close()
    print(textwrap.fill(r["answer"], 100))
    for c in r["citations"]:
        print(f"  [{c['n']}] {c['title']}" + (f" > {c['section']}" if c["section"] else "") + f"  ({c['document_id']})")
    if args.show_retrieved and "retrieved" in r:
        print("\nretrieved (everything the generator was allowed to see):")
        for h in r["retrieved"]:
            print(f"  {h['score']:.4f}  {h['document_id']} > {h['section']}  "
                  f"[{LEVEL_NAMES[h['classification']]}] dense#{h['dense_rank']} sparse#{h['sparse_rank']}")
    if r.get("cached"):
        print("(served from this user's cache)")


def cmd_whoami(args) -> None:
    svc = _service()
    try:
        print(json.dumps(svc.whoami(f"user:{args.user}"), indent=2))
    finally:
        svc.db.close()


def cmd_doctor(args) -> None:
    from .selfcheck import run_checks

    s = _settings()
    print(f"posture checks as role '{args.role}':")
    with psycopg.connect(s.url(args.role)) as conn:
        results = run_checks(conn)
    for name, ok, detail in results:
        print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail.splitlines()[0]})" if detail else ""))
    if not all(ok for _, ok, _ in results):
        sys.exit(1)


def cmd_redteam(args) -> None:
    from .embed import make_embedder
    from .redteam import run

    s = _settings()
    r = run(s, make_embedder(s))
    found = sum(f for f, _ in r.recall.values())
    asked = sum(a for _, a in r.recall.values())
    print(f"\n{r.users} users · {r.probes} attack probes · {len(r.leaks)} leaks · "
          f"{len(r.matrix_mismatches)} policy mismatches · recall@5 on allowed content {found}/{asked}")
    for line in r.matrix_mismatches + r.leaks:
        print("  " + line)
    if r.leaks or r.matrix_mismatches:
        sys.exit(1)


def cmd_audit(args) -> None:
    s = _settings()
    with psycopg.connect(s.url("admin")) as conn:   # only a superuser can read the audit log
        rows = conn.execute("SELECT at, subject, action, cardinality(chunk_ids), detail FROM app.audit_log "
                            "ORDER BY id DESC LIMIT %s", (args.limit,)).fetchall()
    for at, subject, action, n, detail in reversed(rows):
        print(f"{at:%H:%M:%S}  {subject:14} {action:14} chunks={n:<3} {json.dumps(detail)[:80]}")


def cmd_serve(args) -> None:
    from dataclasses import replace

    import uvicorn

    from .api import create_app

    settings = replace(_settings(), dev_mode=True) if args.dev else _settings()
    if settings.dev_mode:
        print("DEV MODE: /dev/token mints tokens for ANY user. Never run like this in production.")
    uvicorn.run(create_app(settings), host=args.host, port=args.port)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="secure-rag", description="Row-level secure RAG engine")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("migrate", help="create roles, schema and RLS policies").set_defaults(fn=cmd_migrate)

    d = sub.add_parser("directory", help="sync users/groups, or change one membership")
    d.add_argument("action", choices=["sync", "grant", "revoke", "deactivate", "activate"])
    d.add_argument("group", nargs="?", help="group:name (or user:name for (de)activate)")
    d.add_argument("member", nargs="?", help="user:name or group:name")
    d.add_argument("--days", type=float, help="grant: expire after N days")
    d.set_defaults(fn=cmd_directory)

    sub.add_parser("ingest", help="load corpus/docs (incremental)").set_defaults(fn=cmd_ingest)

    t = sub.add_parser("token", help="mint a dev JWT for a user")
    t.add_argument("user")
    t.add_argument("--ttl", type=int, default=300)
    t.set_defaults(fn=cmd_token)

    a = sub.add_parser("ask", help="ask a question as a user")
    a.add_argument("user")
    a.add_argument("question")
    a.add_argument("--k", type=int, default=5)
    a.add_argument("--mode", choices=["hybrid", "dense", "sparse"], default="hybrid")
    a.add_argument("--no-cache", action="store_true")
    a.add_argument("--show-retrieved", action="store_true")
    a.set_defaults(fn=cmd_ask)

    w = sub.add_parser("whoami", help="show a user's resolved principals and clearance")
    w.add_argument("user")
    w.set_defaults(fn=cmd_whoami)

    doc = sub.add_parser("doctor", help="run the posture checks as a role")
    doc.add_argument("--role", default="reader", choices=["reader", "ingest", "auth", "scim", "admin"])
    doc.set_defaults(fn=cmd_doctor)

    sub.add_parser("redteam", help="attack every user x every forbidden section").set_defaults(fn=cmd_redteam)

    au = sub.add_parser("audit", help="show the audit log (superuser)")
    au.add_argument("--limit", type=int, default=20)
    au.set_defaults(fn=cmd_audit)

    sv = sub.add_parser("serve", help="run the HTTP API")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    sv.add_argument("--dev", action="store_true", help="enable dev tokens + demo page (local only)")
    sv.set_defaults(fn=cmd_serve)

    args = p.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
