"""Import a real Zendesk export into replay records.

Zendesk's incremental export (`/api/v2/incremental/tickets.json`) plus the comments API give
the ticket and the conversation. The other half (what the account looked like, what action
was taken) lives in YOUR systems, so this importer takes three inputs:

    tickets.jsonl    one Zendesk ticket per line (id, created_at, subject, description,
                     requester_id, via.channel, tags, custom_fields)
    snapshots.jsonl  {"ticket_id", "customer": {...}, "orders": [...], "subscription": {...}}
                     reconstructed AS OF the ticket's created_at from the order system's history
    actions.jsonl    {"ticket_id", "category", "action": {"type", "args"}, "reply", "reopened",
                     "csat", "facts": {...}}: from ticket audits, macros and the order system

Tickets without facts can still be replayed; they're scored on agreement with the human
only, and the report flags them. Agreeing a facts schema with the support lead (and
labelling 50-100 tickets by hand) is usually the first week of the engagement.
"""

from __future__ import annotations

import json
from pathlib import Path

from ..data import Action, HumanResolution, Order, Record, Snapshot, Ticket

CHANNEL = {"email": "email", "web": "email", "chat": "chat", "messaging": "chat", "voice": "phone", "api": "email"}


def _lines(p: Path) -> dict[str, dict]:
    out = {}
    for line in p.read_text().splitlines():
        d = json.loads(line)
        out[str(d.get("ticket_id", d.get("id")))] = d
    return out


def load(tickets: Path, snapshots: Path, actions: Path) -> list[Record]:
    t, s, a = _lines(tickets), _lines(snapshots), _lines(actions)
    records = []
    for tid, z in t.items():
        if tid not in s or tid not in a:
            continue                          # can't replay without the account state and the outcome
        snap, act = s[tid], a[tid]
        cust = snap["customer"]
        records.append(Record(
            ticket=Ticket(id=f"ZD-{tid}", created_at=z["created_at"].replace("Z", ""), channel=CHANNEL.get(z.get("via", {}).get("channel", "email"), "email"),
                          customer_id=str(z.get("requester_id", cust.get("id"))), subject=z.get("subject") or "", body=z.get("description") or ""),
            snapshot=Snapshot(customer_id=str(cust.get("id")), name=cust.get("name", ""), email=cust.get("email", ""),
                              orders=[Order(**o) for o in snap.get("orders", [])], subscription=snap.get("subscription")),
            human=HumanResolution(category=act["category"], action=Action(**act["action"]), reply=act.get("reply", ""),
                                  kb_used=act.get("kb_used", []), reopened=bool(act.get("reopened")), csat=act.get("csat")),
            facts={"category": act["category"], **act.get("facts", {})}, language=act.get("language", "en")))
    return sorted(records, key=lambda r: r.ticket.created_at)
