"""The directory: users, groups and who is in which group.

In production this is fed by SCIM from your identity provider (Okta, Entra ID,
Ping) or an LDAP sync. Here `corpus/directory.toml` plays the IdP, and `sync()`
plays the SCIM job. It runs as `rag_scim`, the only role allowed to change membership.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from psycopg.types.json import Jsonb

from .config import LEVELS, Settings
from .db import connect


@dataclass
class Directory:
    users: dict[str, dict] = field(default_factory=dict)                  # "user:jordan" -> attributes
    groups: dict[str, str] = field(default_factory=dict)                  # "group:hr" -> display name
    memberships: dict[tuple[str, str], datetime | None] = field(default_factory=dict)  # (group, member) -> expiry


def load_directory(path: Path, now: datetime | None = None) -> Directory:
    """Parse directory.toml. `expires_in_days` is relative so the demo stays valid forever."""
    now = now or datetime.now(timezone.utc)
    data = tomllib.loads(path.read_text())
    d = Directory()
    for name, u in data.get("users", {}).items():
        if u["clearance"] not in LEVELS:
            raise ValueError(f"user {name}: unknown clearance {u['clearance']}")
        d.users[f"user:{name}"] = u
    for name, g in data.get("groups", {}).items():
        gid = f"group:{name}"
        d.groups[gid] = g.get("name", name)
        expiring = g.get("expires_in_days", {})
        for member in g.get("members", []):
            days = expiring.get(member)
            d.memberships[(gid, member)] = None if days is None else now + timedelta(days=days)
    known = set(d.users) | set(d.groups)
    for group, member in d.memberships:
        if member not in known:
            raise ValueError(f"{group}: unknown member {member}")
    return d


def sync(settings: Settings, path: Path) -> dict[str, int]:
    """Make the database match the file, in ONE transaction. Missing users are deactivated
    (kept for the audit trail), missing memberships are deleted: de-provisioning is instant."""
    d = load_directory(path)
    with connect(settings, "scim") as conn, conn.transaction():
        for uid, u in d.users.items():
            conn.execute(
                """INSERT INTO rls.principals (id, display_name, clearance, active, attributes)
                   VALUES (%s, %s, %s, %s, %s)
                   ON CONFLICT (id) DO UPDATE SET display_name = EXCLUDED.display_name,
                     clearance = EXCLUDED.clearance, active = EXCLUDED.active, attributes = EXCLUDED.attributes""",
                (uid, u["name"], LEVELS[u["clearance"]], u.get("active", True),
                 Jsonb({k: u[k] for k in ("title", "department") if k in u})),
            )
        for gid, name in d.groups.items():
            conn.execute(
                """INSERT INTO rls.principals (id, display_name, active) VALUES (%s, %s, true)
                   ON CONFLICT (id) DO UPDATE SET display_name = EXCLUDED.display_name, active = true""",
                (gid, name),
            )
        ids = list(d.users) + list(d.groups)
        deactivated = conn.execute("UPDATE rls.principals SET active = false WHERE active AND id <> ALL(%s)",
                                   (ids,)).rowcount
        pairs = [f"{g}|{m}" for g, m in d.memberships]
        removed = conn.execute("DELETE FROM rls.memberships WHERE group_id || '|' || member_id <> ALL(%s)",
                               (pairs,)).rowcount
        for (group, member), until in d.memberships.items():
            conn.execute(
                """INSERT INTO rls.memberships (group_id, member_id, valid_until) VALUES (%s, %s, %s)
                   ON CONFLICT (group_id, member_id) DO UPDATE SET valid_until = EXCLUDED.valid_until""",
                (group, member, until),
            )
    return {"users": len(d.users), "groups": len(d.groups), "memberships": len(d.memberships),
            "deactivated": deactivated, "memberships_removed": removed}


# Single changes, the way a SCIM PATCH from the IdP would arrive.

def grant(settings: Settings, group: str, member: str, days: float | None = None) -> None:
    until = datetime.now(timezone.utc) + timedelta(days=days) if days is not None else None
    with connect(settings, "scim") as conn:
        conn.execute("""INSERT INTO rls.memberships (group_id, member_id, valid_until) VALUES (%s, %s, %s)
                        ON CONFLICT (group_id, member_id) DO UPDATE SET valid_until = EXCLUDED.valid_until""",
                     (group, member, until))


def revoke(settings: Settings, group: str, member: str) -> int:
    with connect(settings, "scim") as conn:
        return conn.execute("DELETE FROM rls.memberships WHERE group_id = %s AND member_id = %s",
                            (group, member)).rowcount


def set_active(settings: Settings, principal: str, active: bool) -> int:
    with connect(settings, "scim") as conn:
        return conn.execute("UPDATE rls.principals SET active = %s WHERE id = %s", (active, principal)).rowcount
