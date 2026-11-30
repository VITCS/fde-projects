"""Run every historical ticket through the agent in shadow mode, in parallel, cached and
resumable, and write one line per ticket: what it proposed, why, and how it scored."""

from __future__ import annotations

import asyncio
import json
import os
import time
from dataclasses import asdict
from pathlib import Path

from .agent import decide
from .cache import Cache
from .clean import clean, find_duplicates
from .data import KBArticle, Record
from .retrieval import in_force, search
from .score import score_ticket


def human_note(rec: Record) -> str:
    a = rec.human.action
    return f"I resolved this with {a.type} {json.dumps(a.args)}."


async def run(agent, records: list[Record], kb: list[KBArticle], out: Path, cache: Cache | None = None,
              concurrency: int = 4, leak: bool = False, progress: bool = True) -> list[dict]:
    os.environ["REPLAY_MODE"] = "1"                     # LiveTools refuse to start from here on
    cleaned = {r.ticket.id: clean(r.ticket.body) for r in records}
    dupes = find_duplicates([(r.ticket.id, r.ticket.customer_id, r.ticket.created_at, cleaned[r.ticket.id].text) for r in records])
    sem = asyncio.Semaphore(concurrency)
    rows: list[dict] = []
    done = 0
    t0 = time.perf_counter()

    async def one(rec: Record) -> None:
        nonlocal done
        c = cleaned[rec.ticket.id]
        docs = search(kb, rec.ticket.subject + " " + c.text, rec.ticket.created_at, leak=leak)
        if not leak:
            assert all(d.created_at <= rec.ticket.created_at[:10] for d in docs), "future article leaked into a replay"
        async with sem:
            d = await decide(agent, rec.ticket, c, rec.snapshot, docs, cache, human_note(rec) if leak else None)
        s = score_ticket(rec, d.raw, d.tools.proposal, d.error, {a.id for a in in_force(kb, rec.ticket.created_at)},
                         duplicate=rec.ticket.id in dupes)
        rows.append({"ticket": rec.ticket.id, "created_at": rec.ticket.created_at, "language": rec.language, "channel": rec.ticket.channel,
                     "clean_text": c.text, "kb": [a.id for a in docs], "raw": d.raw, "proposed": asdict(d.tools.proposal),
                     "writes_recorded": len(d.tools.writes), "model_ms": round(d.model_ms), "score": asdict(s),
                     "human": {"action": asdict(rec.human.action), "reply": rec.human.reply, "reopened": rec.human.reopened, "csat": rec.human.csat}})
        done += 1
        if progress and done % 50 == 0:
            print(f"  {agent.name}: {done}/{len(records)} ({time.perf_counter() - t0:.0f} s)", flush=True)

    await asyncio.gather(*(one(r) for r in records))
    rows.sort(key=lambda r: r["created_at"])
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return rows
