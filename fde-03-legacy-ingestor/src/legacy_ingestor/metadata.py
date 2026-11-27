"""Metadata you can FILTER on later ("only 2017 documents", "only this customer").
Dates are the most valuable and the messiest: filenames, letterheads, body text."""

from __future__ import annotations

import re
from datetime import date

MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"], 1)}
_PATTERNS = [
    (re.compile(r"\b(19[9]\d|20[0-3]\d)-(\d{2})-(\d{2})\b"), lambda m: (int(m[1]), int(m[2]), int(m[3]))),  # 2017-03-02
    (re.compile(r"\b(" + "|".join(MONTHS) + r")\s+(\d{1,2}),?\s+(19[9]\d|20[0-3]\d)\b", re.I),
     lambda m: (int(m[3]), MONTHS[m[1].lower()], int(m[2]))),  # March 2, 2017
    (re.compile(r"\b(\d{1,2})/(\d{1,2})/(19[9]\d|20[0-3]\d)\b"), lambda m: (int(m[3]), int(m[1]), int(m[2]))),  # 03/02/2017 (US)
]


def detect_date(text: str, filename: str = "") -> date | None:
    """Earliest-in-text wins (letterhead dates come first). Falls back to a year in the filename."""
    found: list[tuple[int, date]] = []
    head = text[:3000]  # the date is nearly always near the top: don't scan whole books
    for rx, parts in _PATTERNS:
        for m in rx.finditer(head):
            try:
                found.append((m.start(), date(*parts(m))))
            except ValueError:
                continue
    if found:
        return min(found)[1]
    m = re.search(r"(19[9]\d|20[0-3]\d)", filename)
    return date(int(m[1]), 1, 1) if m else None
