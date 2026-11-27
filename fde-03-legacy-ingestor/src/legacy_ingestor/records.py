"""Turning decoded mainframe rows into text an embedding model understands.

Embedding `00012345|P|JANE DOE|...` works badly: the model sees codes, not meaning.
Instead we:
  * decode codes with the copybook's 88-levels  ('P' -> "personal", 'D' -> "delinquent"),
  * normalise legacy dates (YYYYMMDD, CYYMMDD, 00000000 = unknown),
  * GROUP related rows (a customer + their recent transactions = one entity card),
  * write a short, factual paragraph, while keeping the raw values as metadata
    for exact filtering.
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import date
from decimal import Decimal
from typing import Any, Iterable

from .models import Unit

CUST_TYPES = {"P": "personal", "B": "business"}
STATUS = {"A": "active", "C": "closed", "D": "delinquent"}
TXN_CODES = {"DEP": "deposit", "WDL": "withdrawal", "FEE": "fee", "XFR": "transfer"}

# Legacy free text is full of shop-specific abbreviations. Expanding them helps both
# humans and embeddings. Build this list WITH the customer's operations team.
ABBREVIATIONS = {
    "CUST": "customer", "ACCT": "account", "PMT": "payment", "PMTS": "payments", "BAL": "balance",
    "RE": "regarding", "W/": "with", "MSG": "message", "LVM": "left voicemail", "CB": "call back",
    "OD": "overdraft", "NSF": "non-sufficient funds", "CHG": "charge", "REQ": "requested",
    "APPR": "approved", "DECL": "declined", "ADDR": "address", "XFER": "transfer", "INFO": "information", "CHK": "check",
}


def parse_yyyymmdd(value: Any) -> date | None:
    """9(8) dates: 20170302 -> 2017-03-02. 0, 99999999 and impossible dates -> None."""
    s = str(value or "").split(".")[0].rjust(8, "0")
    if s in ("00000000", "99999999"):
        return None
    try:
        return date(int(s[:4]), int(s[4:6]), int(s[6:]))
    except ValueError:
        return None


def parse_cyymmdd(value: Any) -> date | None:
    """9(7) "century" dates (a Y2K-era trick): C=0 -> 19YY, C=1 -> 20YY. 1170302 -> 2017-03-02."""
    s = str(value or "").split(".")[0].rjust(7, "0")
    try:
        return date(1900 + 100 * int(s[0]) + int(s[1:3]), int(s[3:5]), int(s[5:]))
    except ValueError:
        return None


def money(v: Decimal | None) -> str:
    return "unknown" if v is None else f"{'-' if v < 0 else ''}${abs(v):,.2f}"


def both_forms(text: str) -> str:
    """Index BOTH forms: the expanded one helps meaning-based (dense) search, the raw
    one keeps exact codes findable by keyword (sparse) search, e.g. someone pasting
    'NSF CHG RETURNED CHK 1043' straight from a mainframe screen."""
    expanded = expand_abbreviations(text)
    return expanded if expanded.lower() == text.lower() else f"{expanded} (original: {text})"


def expand_abbreviations(text: str) -> str:
    """'CUST CALLED RE LATE PMT' -> 'customer called regarding late payment'."""
    def repl(m: re.Match) -> str:
        word = m.group(0)
        return ABBREVIATIONS.get(word.upper(), word)
    expanded = re.sub(r"[A-Za-z]+/?", repl, text)
    if text.isupper():  # ALL-CAPS mainframe text reads better as a normal sentence
        expanded = expanded.lower()
        expanded = expanded[:1].upper() + expanded[1:]
    return expanded


def customer_units(customers: Iterable[dict[str, Any]], transactions: Iterable[dict[str, Any]], recent: int = 5) -> list[Unit]:
    """One Unit per customer: profile + their most recent transactions (grouping!)."""
    by_cust: dict[int, list[dict]] = defaultdict(list)
    for t in transactions:
        by_cust[int(t["TXN-CUST-ID"] or 0)].append(t)

    units = []
    for c in customers:
        cid = int(c["CUST-ID"] or 0)
        opened = parse_yyyymmdd(c.get("OPEN-DATE"))
        if c.get("CUST-ADDR-TYPE") == "F":
            where = f"{c.get('FADDR-LINE-1', '')}, {c.get('FADDR-POSTCODE', '')} {c.get('FADDR-COUNTRY', '')}"
        else:
            where = f"{c.get('ADDR-LINE-1', '')}, {c.get('ADDR-CITY', '')} {c.get('ADDR-STATE', '')} {int(c.get('ADDR-ZIP') or 0):05d}"
        phones = [p for p in (c.get("PHONE-NUMBERS") or [])[: int(c.get("PHONE-COUNT") or 0)] if p]

        lines = [
            f"Customer {cid:08d}: {c.get('CUST-NAME', '').title()}, a {CUST_TYPES.get(c.get('CUST-TYPE'), 'unknown-type')} customer.",
            f"Address: {re.sub(r'\s+', ' ', where).strip()}.",
            f"Account opened {opened.isoformat() if opened else 'on an unknown date'}; status {STATUS.get(c.get('STATUS-CODE'), 'unknown')}.",
            f"Balance {money(c.get('BALANCE'))}, credit limit {money(c.get('CREDIT-LIMIT'))}, risk score {c.get('RISK-SCORE')}.",
        ]
        if phones:
            lines.append("Phone: " + ", ".join(phones) + ".")

        txns = sorted(by_cust.get(cid, []), key=lambda t: str(t.get("TXN-DATE")), reverse=True)
        if txns:
            lines.append(f"Most recent of {len(txns)} transactions:")
            for t in txns[:recent]:
                d = parse_cyymmdd(t.get("TXN-DATE"))
                memo = (t.get("TXN-MEMO") or "").strip()
                lines.append(f"- {d.isoformat() if d else 'unknown date'} {TXN_CODES.get(t.get('TXN-CODE'), t.get('TXN-CODE'))} "
                             f"{money(t.get('TXN-AMOUNT'))}{': ' + both_forms(memo) if memo else ''}")

        units.append(Unit(
            source_id=f"custmast:{cid:08d}",
            kind="record",
            title=f"Customer {cid:08d}",
            text="\n".join(lines),
            metadata={
                "customer_id": f"{cid:08d}",
                "status": STATUS.get(c.get("STATUS-CODE"), "unknown"),
                "year": opened.year if opened else None,
                "date": opened.isoformat() if opened else None,
                "transactions": len(txns),
            },
        ))
    return units


def note_units(rows: Iterable[dict[str, Any]]) -> list[Unit]:
    """DB2 free-text notes, one Unit per note, abbreviations expanded."""
    units = []
    for r in rows:
        created = str(r.get("CREATED_TS") or "")[:10]
        units.append(Unit(
            source_id=f"db2:loan_notes:{r['NOTE_ID']}",
            kind="note",
            title=f"Loan note {r['NOTE_ID']} for customer {int(r['CUST_ID']):08d}",
            text=f"Agent {r.get('AGENT', '?')} on {created} about customer {int(r['CUST_ID']):08d}: {both_forms(str(r.get('NOTE_TEXT', '')))}",
            metadata={"customer_id": f"{int(r['CUST_ID']):08d}", "date": created or None,
                      "year": int(created[:4]) if created[:4].isdigit() else None},
        ))
    return units
