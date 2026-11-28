"""Redaction and the egress guard: the last check before anything leaves the building.

Redaction swaps each span for a typed placeholder ([NAME_1], [SSN_1]); the same value gets
the same placeholder, so the cloud model can still tell "the same person" from "another one".

The guard then re-screens the redacted text with the rules and searches for every string
the model flagged. Anything still there → nothing is sent. Fail closed.
"""

from __future__ import annotations

import re

from .detect import screen
from .models import Span


class EgressBlocked(Exception):
    pass


def redact(text: str, spans: list[Span]) -> str:
    numbers: dict[tuple[str, str], str] = {}
    counts: dict[str, int] = {}
    out, pos = [], 0
    for s in sorted(spans, key=lambda s: s.start):
        if s.start < pos:
            continue
        key = (s.kind, s.text.lower())
        if key not in numbers:
            counts[s.kind] = counts.get(s.kind, 0) + 1
            numbers[key] = f"[{s.kind}_{counts[s.kind]}]"
        out += [text[pos:s.start], numbers[key]]
        pos = s.end
    out.append(text[pos:])
    return "".join(out)


def guard(redacted: str, spans: list[Span]) -> None:
    leftover = screen(redacted)
    if leftover:
        raise EgressBlocked(f"rules still find {[s.kind for s in leftover]} after redaction")
    for s in spans:
        if len(s.text) >= 3 and re.search(r"(?<!\w)" + re.escape(s.text) + r"(?!\w)", redacted, re.I):
            raise EgressBlocked(f"a flagged {s.kind} is still present after redaction")
