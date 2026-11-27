"""Turning text into vectors. TWO kinds per chunk, because legacy data needs both:

  dense  (bge-small, 384 numbers): captures MEANING. "overdraft charge" ~ "OD fee".
  sparse (BM25 keyword weights)  : captures EXACT tokens. Customer 00010017, error
                                   code E-4521, form 1099-INT. Dense models are bad at these.

Both run locally on CPU with ONNX (fastembed): no API calls, works air-gapped once
the model files are cached.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Iterable, Iterator

import numpy as np


@dataclass
class Sparse:
    indices: list[int]
    values: list[float]


class FastEmbedder:
    def __init__(self, dense_model: str, sparse_model: str, batch_size: int = 64):
        from fastembed import SparseTextEmbedding, TextEmbedding  # heavy import: only when used

        self.dense = TextEmbedding(model_name=dense_model)
        self.sparse = SparseTextEmbedding(model_name=sparse_model)
        self.batch_size = batch_size
        self.dim = len(next(iter(self.dense.embed(["dimension probe"]))))

    def embed_documents(self, texts: list[str]) -> Iterator[tuple[list[float], Sparse]]:
        # Batching = one model call per 64 texts instead of 64 calls: ~10x throughput.
        dense = self.dense.embed(texts, batch_size=self.batch_size)
        sparse = self.sparse.embed(texts, batch_size=self.batch_size)
        for d, s in zip(dense, sparse):
            yield d.tolist(), Sparse(s.indices.tolist(), s.values.tolist())

    def embed_query(self, text: str) -> tuple[list[float], Sparse]:
        # query_embed adds the model's query instruction ("Represent this sentence
        # for searching relevant passages: ..."). Retrieval models expect it.
        d = next(iter(self.dense.query_embed(text)))
        s = next(iter(self.sparse.query_embed(text)))
        return d.tolist(), Sparse(s.indices.tolist(), s.values.tolist())


class HashEmbedder:
    """Deterministic, dependency-free stand-in FOR TESTS ONLY (feature hashing of words).
    It makes the unit tests fast and offline; its search quality is poor."""

    def __init__(self, dim: int = 384):
        self.dim = dim

    @staticmethod
    def _tokens(text: str) -> list[str]:
        return re.findall(r"[a-z0-9]+", text.lower())

    def _bucket(self, token: str, mod: int) -> int:
        return int.from_bytes(hashlib.blake2b(token.encode(), digest_size=8).digest(), "big") % mod

    def _one(self, text: str) -> tuple[list[float], Sparse]:
        vec = np.zeros(self.dim)
        counts: dict[int, float] = {}
        for t in self._tokens(text):
            vec[self._bucket(t, self.dim)] += 1
            idx = self._bucket(t, 2**31)
            counts[idx] = counts.get(idx, 0) + 1.0
        norm = np.linalg.norm(vec) or 1.0
        return (vec / norm).tolist(), Sparse(list(counts), list(counts.values()))

    def embed_documents(self, texts: Iterable[str]):
        for t in texts:
            yield self._one(t)

    def embed_query(self, text: str):
        return self._one(text)


def make_embedder(settings) -> FastEmbedder | HashEmbedder:
    if settings.embedder == "hash":
        return HashEmbedder()
    return FastEmbedder(settings.dense_model, settings.sparse_model, settings.embed_batch)
