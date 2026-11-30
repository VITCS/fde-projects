"""Help-centre search, with time travel.

The agent may only see articles that EXISTED when the ticket arrived. Replaying a March
ticket with an article written in September is a leak: the agent "knows" something the
human couldn't have, and the score is inflated (or, with a changed policy, wrong).
`search()` filters by date first, then ranks with BM25.
"""

from __future__ import annotations

import math
import re
from collections import Counter

from .data import KBArticle

# A small bridge so non-English tickets still find English articles.
BRIDGE = {"pedido": "order", "bestellung": "order", "commande": "order", "devolver": "return refund", "zurückgeben": "return refund",
          "geld": "refund", "roto": "damaged broken", "cassé": "damaged broken", "kaputt": "damaged broken", "llegó": "arrived",
          "cancelen": "cancel", "kündigen": "cancel", "suscripción": "subscription", "abo": "subscription", "wo": "where", "dónde": "where", "où": "where"}


def _tokens(s: str) -> list[str]:
    words = re.findall(r"\w+", s.lower())
    return [t for w in words for t in BRIDGE.get(w, w).split()]


def in_force(articles: list[KBArticle], at: str) -> list[KBArticle]:
    day = at[:10]
    return [a for a in articles if a.created_at <= day and (a.retired_at is None or a.retired_at > day)]


def search(articles: list[KBArticle], query: str, at: str, k: int = 4, leak: bool = False) -> list[KBArticle]:
    docs = articles if leak else in_force(articles, at)
    toks = [_tokens(a.title + " " + a.body) for a in docs]
    avg = sum(map(len, toks)) / max(1, len(toks))
    df = Counter(t for d in toks for t in set(d))
    q = _tokens(query)
    scored = []
    for a, d in zip(docs, toks):
        tf = Counter(d)
        s = sum(math.log(1 + (len(docs) - df[t] + 0.5) / (df[t] + 0.5)) * tf[t] * 2.2 / (tf[t] + 1.2 * (0.25 + 0.75 * len(d) / avg))
                for t in q if t in tf)
        scored.append((s, a))
    hits = [a for s, a in sorted(scored, key=lambda x: -x[0]) if s > 0][:k]
    # Always include the article that states the current refund limit: policy, not search luck.
    for a in docs:
        if a.id.startswith("KB-REFUND-LIMIT") and a not in hits:
            hits.append(a)
    return hits
