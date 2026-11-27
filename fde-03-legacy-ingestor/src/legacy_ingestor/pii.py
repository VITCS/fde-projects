"""PII redaction BEFORE anything is embedded.

Vectors can leak their source text (embedding inversion is a real attack), and
vector stores get copied around. So sensitive values never reach the embedder.

We PSEUDONYMISE instead of blanking: the same SSN always becomes the same token
([SSN#3fa91c2e]), computed with a keyed hash (HMAC). Analysts can still see that two
documents mention the same person, but nobody can reverse the token without the key.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from collections import Counter

SSN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
CARD = re.compile(r"\b(?:\d[ -]?){12,18}\d\b")
EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")
ACCOUNT = re.compile(r"\b(?:acct|account)\s*(?:no\.?|number|#)?\s*:?\s*(\d{8,17})\b", re.I)


def luhn_ok(number: str) -> bool:
    """Card numbers carry a checksum digit. Checking it stops us redacting every
    16-digit reference number (fewer false positives)."""
    digits = [int(d) for d in re.sub(r"\D", "", number)][::-1]
    total = sum(d if i % 2 == 0 else (d * 2 - 9 if d * 2 > 9 else d * 2) for i, d in enumerate(digits))
    return len(digits) >= 13 and total % 10 == 0


class Redactor:
    def __init__(self, key: str):
        self.key = key.encode()
        self.counts: Counter[str] = Counter()

    def _token(self, kind: str, value: str) -> str:
        self.counts[kind] += 1
        normalized = re.sub(r"\W", "", value.lower())
        return f"[{kind}#{hmac.new(self.key, normalized.encode(), hashlib.sha256).hexdigest()[:8]}]"

    def redact(self, text: str) -> str:
        text = SSN.sub(lambda m: self._token("SSN", m.group(0)), text)
        text = CARD.sub(lambda m: self._token("CARD", m.group(0)) if luhn_ok(m.group(0)) else m.group(0), text)
        text = EMAIL.sub(lambda m: self._token("EMAIL", m.group(0)), text)
        text = ACCOUNT.sub(lambda m: m.group(0).replace(m.group(1), self._token("ACCT", m.group(1))), text)
        return text
