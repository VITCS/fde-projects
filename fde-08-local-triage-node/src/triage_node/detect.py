"""Rules first: structured PII that a regex plus a checksum finds better than any model.

Fast (microseconds), deterministic, and explainable. The model handles what rules can't
(names, addresses, diagnoses written in prose). Every rule pairs a pattern with
VALIDATION (Luhn, mod-97, valid SSN ranges) or CONTEXT (a keyword nearby), because a
bare pattern either misses real data or flags order numbers.
"""

from __future__ import annotations

import re

from .models import Span

_B = r"(?<![0-9A-Za-z])"   # boundaries: digits glued to letters are identifiers, not PII
_E = r"(?![0-9A-Za-z])"

SSN = re.compile(_B + r"(\d{3})([- ])(\d{2})\2(\d{4})" + _E)
CARD = re.compile(_B + r"\d(?:[ -]?\d){12,18}" + _E)
IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?\b")
EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
PHONE = re.compile(_B + r"(?:\+1[ .-]?)?\(?\d{3}\)?[ .-]\d{3}[ .-]\d{4}" + _E)
DOB = re.compile(r"\b(?:dob|d\.o\.b\.?|date of birth|born(?: on)?)\s*[:\-]?\s*(\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|\d{4}-\d{2}-\d{2})", re.I)
MRN = re.compile(r"\b(?:mrn|medical record(?: number| no\.?)?|patient id)\s*[:#]?\s*([A-Z]{0,3}\d{6,10})\b", re.I)
# A child mentioned with an age under 18. Policy, not privacy detection: anything about a
# minor stays local. The 8B model ignored this rule in its prompt every time (lesson #3).
_KIN = r"(?:son|daughter|child|kid|grandson|granddaughter|stepson|stepdaughter|boy|girl)"
MINOR = re.compile(r"\b(?:my|our|her|his)\s+" + _KIN + r"\b[^.!?]{0,40}?\b(?:is|aged?|turned)\s+(\d{1,2})\b"
                   r"|\b(\d{1,2})[- ]?(?:year|yr)s?[- ]old\s+" + _KIN + r"\b", re.I)
ACCOUNT = re.compile(r"\b(?:account|acct|member|policy)(?: number| no\.?| #|#)?\s*[:#]?\s*(\d{8,12})\b", re.I)


def luhn_ok(d: str) -> bool:
    s = 0
    for i, ch in enumerate(reversed(d)):
        n = int(ch) * (2 if i % 2 else 1)
        s += n - 9 if n > 9 else n
    return s % 10 == 0


def _card_network(d: str) -> bool:
    n, two, four = len(d), int(d[:2]), int(d[:4])
    return ((d[0] == "4" and n in (13, 16, 19)) or ((51 <= two <= 55 or 2221 <= four <= 2720) and n == 16)
            or (two in (34, 37) and n == 15) or ((four == 6011 or two == 65) and 16 <= n <= 19))


def iban_ok(raw: str) -> bool:
    s = raw.replace(" ", "")
    if not 15 <= len(s) <= 34:
        return False
    moved = s[4:] + s[:4]
    return int("".join(str(int(c, 36)) for c in moved)) % 97 == 1


def screen(text: str) -> list[Span]:
    out: list[Span] = []

    def add(kind: str, start: int, end: int) -> None:
        out.append(Span(kind=kind, start=start, end=end, text=text[start:end], source="rules"))

    for m in SSN.finditer(text):
        area, _, group, serial = m.groups()
        if not (area in ("000", "666") or area[0] == "9" or group == "00" or serial == "0000"):
            add("SSN", m.start(), m.end())
    for m in CARD.finditer(text):
        d = re.sub(r"\D", "", m.group())
        if luhn_ok(d) and _card_network(d):
            add("CARD", m.start(), m.end())
    for m in IBAN.finditer(text):
        if iban_ok(m.group()):
            add("IBAN", m.start(), m.end())
    for m in EMAIL.finditer(text):
        add("EMAIL", m.start(), m.end())
    for m in PHONE.finditer(text):
        add("PHONE", m.start(), m.end())
    for m in MINOR.finditer(text):
        age = int(m.group(1) or m.group(2))
        if age < 18:
            add("MINOR", m.start(), m.end())
    for rx, kind in ((DOB, "DOB"), (MRN, "MRN"), (ACCOUNT, "ACCOUNT")):
        for m in rx.finditer(text):
            add(kind, m.start(1), m.end(1))
    return merge(out, text)


def merge(spans: list[Span], text: str) -> list[Span]:
    """Sort and drop spans fully inside another (an SSN inside a 'card' candidate, etc.)."""
    spans = sorted(spans, key=lambda s: (s.start, -(s.end - s.start)))
    kept: list[Span] = []
    for s in spans:
        if kept and s.start < kept[-1].end:
            if s.end > kept[-1].end:   # partial overlap: widen the earlier span
                k = kept[-1]
                kept[-1] = Span(kind=k.kind, start=k.start, end=s.end, text=text[k.start:s.end], source=k.source)
            continue
        kept.append(s)
    return kept
