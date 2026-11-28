"""Finding SSNs and payment card numbers in free text.

Two failure modes, both expensive:
  * a MISS sends a real SSN to a third-party model (a compliance incident),
  * a FALSE POSITIVE replaces an order number or a phone number with a token and
    quietly breaks the model's answer.

So every detector combines a pattern with VALIDATION and, where the pattern alone is
ambiguous, CONTEXT:
  SSN   ddd-dd-dddd with the same separator; area not 000/666/9xx, group not 00,
        serial not 0000. Nine digits without separators only next to words like "SSN".
  CARD  13-19 digits (spaces/dashes allowed in groups), Luhn checksum, AND a known
        issuer prefix (IIN) with a valid length. A Luhn-valid number from no known
        card network (one in ten random numbers passes Luhn!) is not a card.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Finding:
    kind: str        # "SSN" | "CARD"
    start: int
    end: int
    value: str       # exactly as written in the text
    normalized: str  # digits only: the identity used for deterministic tokens
    brand: str = ""  # cards only: VISA, MASTERCARD, AMEX, DISCOVER, JCB, DINERS


# ── SSN ──
_SSN_FORMATTED = re.compile(r"(?<![0-9A-Za-z-])(\d{3})([- ])(\d{2})\2(\d{4})(?![0-9A-Za-z-])")
_SSN_BARE = re.compile(r"(?<![0-9A-Za-z-])(\d{3})(\d{2})(\d{4})(?![0-9A-Za-z-])")
_SSN_CONTEXT = re.compile(r"\b(ssn|ss#|social[\s-]+security|soc\.?\s*sec|taxpayer\s+id|tax\s+id|tin)\b", re.I)


def _valid_ssn(area: str, group: str, serial: str) -> bool:
    return not (area in ("000", "666") or area[0] == "9" or group == "00" or serial == "0000")


# ── cards ──
# Boundaries exclude LETTERS too: digits glued to letters ("ac555710035a" inside a UUID,
# "INV4111…") are identifiers, not cards or SSNs.
_CARD_CANDIDATE = re.compile(r"(?<![0-9A-Za-z-])\d(?:[ -]?\d){12,18}(?![0-9A-Za-z-])")


def luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = ord(ch) - 48
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def card_brand(digits: str) -> str:
    """Issuer from the first digits (IIN/BIN) and length. '' = not a known card network."""
    n = len(digits)
    two, four, six = int(digits[:2]), int(digits[:4]), int(digits[:6])
    if digits[0] == "4" and n in (13, 16, 19):
        return "VISA"
    if (51 <= two <= 55 or 2221 <= four <= 2720) and n == 16:
        return "MASTERCARD"
    if two in (34, 37) and n == 15:
        return "AMEX"
    if (four == 6011 or two == 65 or 644 <= int(digits[:3]) <= 649 or 622126 <= six <= 622925) and 16 <= n <= 19:
        return "DISCOVER"
    if 3528 <= four <= 3589 and 16 <= n <= 19:
        return "JCB"
    if (300 <= int(digits[:3]) <= 305 or two in (36, 38, 39)) and n == 14:
        return "DINERS"
    return ""


def _grouping_ok(raw: str) -> bool:
    """Separators, if any, must form card-like groups (4-4-4-4, 4-6-5, 4-6-4 ...), consistently."""
    if raw.isdigit():
        return True
    seps = set(re.findall(r"[ -]", raw))
    if len(seps) != 1:
        return False
    groups = [len(g) for g in re.split(r"[ -]", raw)]
    return groups in ([4, 4, 4, 4], [4, 6, 5], [4, 6, 4], [4, 4, 4, 1], [4, 4, 4, 4, 3], [4, 4, 4, 3], [4, 4, 4, 4, 1])


_IBAN_PREFIX = re.compile(r"\b[A-Z]{2}\d{2} ?$")   # "DE89 " right before the digits: an IBAN, not a card


def find_pii(text: str) -> list[Finding]:
    findings: list[Finding] = []
    covered = bytearray(len(text))   # positions already claimed by a finding: O(1) overlap checks

    for m in _CARD_CANDIDATE.finditer(text):
        # "4111 1111 1111 1111 1234" (card + zip) is one candidate; also try shorter
        # prefixes made of whole groups, so the card inside is not missed.
        raw = m.group(0)
        if _IBAN_PREFIX.search(text[max(0, m.start() - 5):m.start()]):
            continue
        parts = re.split(r"([ -])", raw)
        options = [raw] + ["".join(parts[:i]) for i in range(len(parts) - 2, 0, -2)]
        for option in options:
            digits = re.sub(r"\D", "", option)
            if 13 <= len(digits) <= 19 and _grouping_ok(option) and luhn_ok(digits) and card_brand(digits):
                end = m.start() + len(option)
                findings.append(Finding("CARD", m.start(), end, option, digits, card_brand(digits)))
                covered[m.start():end] = b"\x01" * (end - m.start())
                break

    def free(a: int, b: int) -> bool:
        return not any(covered[a:b])

    def claim(a: int, b: int) -> None:
        covered[a:b] = b"\x01" * (b - a)

    for m in _SSN_FORMATTED.finditer(text):
        if free(m.start(), m.end()) and _valid_ssn(m.group(1), m.group(3), m.group(4)):
            findings.append(Finding("SSN", m.start(), m.end(), m.group(0), m.group(1) + m.group(3) + m.group(4)))
            claim(m.start(), m.end())
    for m in _SSN_BARE.finditer(text):
        if not free(m.start(), m.end()) or not _valid_ssn(m.group(1), m.group(2), m.group(3)):
            continue
        window = text[max(0, m.start() - 40): m.start()]
        if _SSN_CONTEXT.search(window):
            findings.append(Finding("SSN", m.start(), m.end(), m.group(0), m.group(0)))
            claim(m.start(), m.end())

    return sorted(findings, key=lambda f: f.start)
