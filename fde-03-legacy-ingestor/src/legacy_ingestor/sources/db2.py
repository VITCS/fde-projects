"""Reading tables from a live mainframe database (DB2 for z/OS) safely.

Written against Python's DB-API 2.0, so the SAME code runs with:
  * ibm_db_dbi   (real DB2:  `import ibm_db_dbi; conn = ibm_db_dbi.connect(dsn, user, pwd)`)
  * sqlite3      (our tests and sample "DB2" database)

Production rules this module follows:
  * READ ONLY, and on DB2 `WITH UR` (uncommitted read): never take locks that
    could slow the bank's batch jobs.
  * KEYSET pagination (WHERE key > last_key), not OFFSET: page 10,000 is as fast as page 1.
  * INCREMENTAL: remember the highest change timestamp (a "watermark") and only
    fetch newer rows next time.
  * Bounded batches, so memory stays flat no matter how big the table is.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterator

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*$")


def _ident(name: str) -> str:
    """Table/column names can't be bound as parameters, so allow only safe identifiers."""
    if not _IDENT.match(name):
        raise ValueError(f"unsafe SQL identifier: {name!r}")
    return name


@dataclass
class TableSpec:
    table: str  # e.g. "LOANS.LOAN_NOTES"
    key: str  # unique, indexed, increasing (e.g. NOTE_ID)
    columns: list[str]
    updated_column: str | None = None  # for incremental loads (e.g. UPDATED_TS)


def _paramstyle(conn) -> str:
    module = __import__(type(conn).__module__.split(".")[0])
    return getattr(module, "paramstyle", "qmark")


def iter_rows(conn, spec: TableSpec, *, dialect: str = "db2", since: Any = None, batch_size: int = 500) -> Iterator[dict[str, Any]]:
    """Yield rows as dicts, batch by batch, ordered by the key."""
    cols = ", ".join(_ident(c) for c in spec.columns)
    table, key = _ident(spec.table), _ident(spec.key)
    mark = "?" if _paramstyle(conn) == "qmark" else "%s"

    last_key = None
    while True:
        where, params = [], []
        if last_key is not None:
            where.append(f"{key} > {mark}")
            params.append(last_key)
        if since is not None and spec.updated_column:
            where.append(f"{_ident(spec.updated_column)} > {mark}")
            params.append(since)
        sql = f"SELECT {cols} FROM {table}"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += f" ORDER BY {key}"
        # Same idea, different dialects:
        sql += f" FETCH FIRST {int(batch_size)} ROWS ONLY WITH UR" if dialect == "db2" else f" LIMIT {int(batch_size)}"

        cur = conn.cursor()
        try:
            cur.execute(sql, params)
            rows = cur.fetchall()
        finally:
            cur.close()
        if not rows:
            return
        for row in rows:
            yield dict(zip(spec.columns, row))
        last_key = rows[-1][spec.columns.index(spec.key)]
        if len(rows) < batch_size:
            return
