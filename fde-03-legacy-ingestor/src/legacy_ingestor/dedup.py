"""Finding duplicates in a 10-year archive: the same memo copied into five folders,
re-scanned twice, emailed and printed to PDF...

1. EXACT duplicates: SHA-256 of normalised text. O(n), trivial.
2. NEAR duplicates (a re-scan with different OCR noise): MinHash + LSH.
   Comparing every pair is O(n^2): 100k docs = 5 billion comparisons. LSH only
   compares documents that already share a "band" of their signature, which is
   roughly O(n).
"""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict

import numpy as np

_MERSENNE = np.uint64((1 << 61) - 1)
_MAX32 = np.uint64((1 << 32) - 1)


def normalize_for_hash(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", "", text.lower())).strip()


def content_hash(text: str) -> str:
    return hashlib.sha256(normalize_for_hash(text).encode()).hexdigest()


class MinHasher:
    """A MinHash signature is a fixed-size fingerprint (128 numbers). The share of
    positions where two signatures agree estimates the Jaccard similarity of the
    documents' word-shingle sets. Vectorised with numpy: one pass, no Python loops
    over permutations."""

    def __init__(self, num_perm: int = 128, shingle: int = 5, seed: int = 7):
        rng = np.random.default_rng(seed)
        self.a = rng.integers(1, int(_MERSENNE), num_perm, dtype=np.uint64)
        self.b = rng.integers(0, int(_MERSENNE), num_perm, dtype=np.uint64)
        self.k = shingle
        self.num_perm = num_perm

    def signature(self, text: str) -> np.ndarray:
        words = normalize_for_hash(text).split()
        shingles = {" ".join(words[i:i + self.k]) for i in range(max(1, len(words) - self.k + 1))}
        hashes = np.array([int.from_bytes(hashlib.blake2b(s.encode(), digest_size=4).digest(), "big") for s in shingles], dtype=np.uint64)
        # (a*h + b) mod p for every (permutation, shingle) at once; keep the minimum per permutation
        permuted = (np.outer(hashes, self.a) + self.b) % _MERSENNE & _MAX32
        return permuted.min(axis=0)


def similarity(sig1: np.ndarray, sig2: np.ndarray) -> float:
    return float(np.mean(sig1 == sig2))


def near_duplicate_pairs(signatures: dict[str, np.ndarray], bands: int = 32, threshold: float = 0.8) -> list[tuple[str, str, float]]:
    """LSH: split each signature into bands of rows; docs sharing ANY identical band
    become candidates; only candidates get the full comparison."""
    if not signatures:
        return []
    rows = next(iter(signatures.values())).shape[0] // bands
    buckets: dict[tuple, list[str]] = defaultdict(list)
    for doc_id, sig in signatures.items():
        for b in range(bands):
            buckets[(b, sig[b * rows:(b + 1) * rows].tobytes())].append(doc_id)
    candidates = {tuple(sorted((x, y))) for ids in buckets.values() if len(ids) > 1 for i, x in enumerate(ids) for y in ids[i + 1:]}
    pairs = []
    for x, y in sorted(candidates):
        sim = similarity(signatures[x], signatures[y])
        if sim >= threshold:
            pairs.append((x, y, round(sim, 3)))
    return pairs
