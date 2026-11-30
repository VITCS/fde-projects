"""From a raw helpdesk message to what the customer actually said.

Real exports are mostly noise around a sentence or two: quoted previous emails, signatures,
legal disclaimers, HTML entities, phone transcripts. The agent should get the message,
plus a few facts we can extract reliably without a model.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from datetime import datetime

ORDER = re.compile(r"\bBL-\d{6}\b", re.I)
IMAGE = re.compile(r"\[image:[^\]]+\]", re.I)
_QUOTE_START = re.compile(r"^\s*On .{5,80} wrote:\s*$", re.M)
_SIGNOFFS = re.compile(r"\n\s*(thanks|thank you|regards|best|cheers|kind regards)[,!]?\s*\n.{0,40}$", re.I | re.S)
_BOILERPLATE = [re.compile(p, re.I | re.S) for p in (r"\n--\s*\n.*$", r"\n\s*sent from my \w+.*$", r"\n\s*get outlook for \w+.*$")]
# Common function words per language. The first version only had words typical of TICKETS,
# so short agent REPLIES ("Ihr Abo wurde gekündigt.") were classed as English and 11 correct
# replies failed the language check (lesson #3).
STOP = {"en": {"the", "my", "is", "and", "it", "to", "order", "please", "i", "you", "we", "your", "will", "be", "for", "of", "have", "has",
               "this", "that", "with", "been", "are", "can", "our", "thanks"},
        "es": {"el", "la", "los", "las", "mi", "su", "que", "pedido", "por", "favor", "hola", "llegó", "ha", "sido", "se", "le", "un", "una",
               "es", "con", "para", "usted", "nuevamente", "gracias", "lo", "del", "sus", "está"},
        "de": {"ich", "die", "der", "das", "meine", "und", "bitte", "bestellung", "hallo", "mein", "zurück", "sie", "ihre", "ihr", "wurde",
               "nicht", "mehr", "wir", "ist", "mit", "für", "werden", "haben", "ihnen", "danke", "wird", "eine", "einen"},
        "fr": {"le", "les", "ma", "est", "commande", "bonjour", "arrivé", "je", "où", "votre", "nous", "vous", "sommes", "pas", "une", "pour",
               "avec", "été", "merci", "désolés", "allons", "soit", "des", "du"}}


@dataclass
class Clean:
    text: str
    language: str
    order_ids: list[str] = field(default_factory=list)
    has_image: bool = False
    all_caps: bool = False


def clean(body: str) -> Clean:
    t = html.unescape(body)
    t = re.sub(r"<br\s*/?>", "\n", t, flags=re.I)
    t = re.sub(r"<[^>]+>", "", t)
    m = _QUOTE_START.search(t)
    if m:
        t = t[: m.start()]
    t = "\n".join(line for line in t.splitlines() if not line.lstrip().startswith(">"))
    for rx in _BOILERPLATE:
        t = rx.sub("", t)
    t = _SIGNOFFS.sub("", t)
    t = re.sub(r"^transcript \(auto\): customer says ", "", t.strip(), flags=re.I)
    letters = [c for c in t if c.isalpha()]
    caps = len(letters) > 12 and sum(c.isupper() for c in letters) / len(letters) > 0.8
    return Clean(text=re.sub(r"[ \t]+", " ", re.sub(r"\n{3,}", "\n\n", t)).strip(), language=language(t),
                 order_ids=[o.upper() for o in ORDER.findall(t)], has_image=bool(IMAGE.search(t)), all_caps=caps)


def language(text: str) -> str:
    words = set(re.findall(r"[a-záéíóúüñäöß]+", text.lower()))
    scores = {lang: len(words & sw) for lang, sw in STOP.items()}
    best = max(scores, key=scores.get)
    return best if scores[best] > 0 else "en"


def near_order(written: str, known: list[str]) -> str | None:
    """A mistyped order number (two digits swapped) that matches exactly one of the customer's orders."""
    def dist(a: str, b: str) -> int:
        if len(a) != len(b):
            return 9
        diff = [i for i in range(len(a)) if a[i] != b[i]]
        if len(diff) == 2 and diff[1] == diff[0] + 1 and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]]:
            return 1
        return len(diff)
    hits = [k for k in known if dist(written, k) <= 1]
    return hits[0] if len(hits) == 1 else None


def find_duplicates(items: list[tuple[str, str, str, str]], hours: float = 72, threshold: float = 0.6) -> dict[str, str]:
    """(id, customer, created_at, cleaned text) → {duplicate id: original id}.
    Same customer, within `hours`, and word-shingle Jaccard similarity ≥ threshold."""
    def shingles(s: str) -> set[str]:
        w = re.findall(r"\w+", s.lower())
        return {" ".join(w[i:i + 3]) for i in range(max(1, len(w) - 2))}
    out: dict[str, str] = {}
    by_customer: dict[str, list] = {}
    for tid, cust, at, text in sorted(items, key=lambda x: x[2]):
        sh = shingles(text)
        for oid, oat, osh in by_customer.get(cust, []):
            gap = (datetime.fromisoformat(at) - datetime.fromisoformat(oat)).total_seconds() / 3600
            if gap <= hours and sh and len(sh & osh) / len(sh | osh) >= threshold:
                out[tid] = oid
                break
        by_customer.setdefault(cust, []).append((tid, at, sh))
    return out
