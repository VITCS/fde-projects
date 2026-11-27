"""Text -> vector. Runs locally (ONNX on CPU): no document text ever leaves the machine.

Sending restricted M&A text to a third-party embedding API would be a leak in itself,
before retrieval even starts. Local models keep the whole pipeline inside the boundary.
"""

from __future__ import annotations

import hashlib
import os
import re

import numpy as np

from .config import Settings

DIM = 384   # must match `vector(384)` in db/001_schema.sql


class FastEmbedder:
    name = "fastembed"
    # Cosine distance above which a chunk is "not about this question". Measured on this
    # corpus with bge-small: relevant questions 0.11-0.35, off-topic ones 0.38-0.58.
    # Re-measure for YOUR corpus and model (see the tutorial): it is a quality knob, not security.
    max_distance = 0.40

    def __init__(self, settings: Settings):
        os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
        from fastembed import TextEmbedding   # heavy import: only when actually used

        self.model = TextEmbedding(model_name=settings.dense_model, cache_dir=settings.model_cache)
        self.name = f"fastembed:{settings.dense_model}"

    def embed_documents(self, texts: list[str]) -> list[np.ndarray]:
        return list(self.model.embed(texts, batch_size=64))

    def embed_query(self, text: str) -> np.ndarray:
        # query_embed adds the retrieval instruction the model was trained with.
        return next(iter(self.model.query_embed(text)))


class HashEmbedder:
    """Deterministic, dependency-free stand-in FOR TESTS (feature hashing of words).

    Security tests must pass with ANY embedder: if access control depended on the
    model being good, it would not be access control."""

    name = "hash"
    max_distance = 0.75

    def _one(self, text: str) -> np.ndarray:
        vec = np.zeros(DIM, dtype=np.float32)
        for token in re.findall(r"[a-z0-9]+", text.lower()):
            vec[int.from_bytes(hashlib.blake2b(token.encode(), digest_size=4).digest(), "big") % DIM] += 1
        return vec / (np.linalg.norm(vec) or 1.0)

    def embed_documents(self, texts: list[str]) -> list[np.ndarray]:
        return [self._one(t) for t in texts]

    def embed_query(self, text: str) -> np.ndarray:
        return self._one(text)


def make_embedder(settings: Settings):
    return HashEmbedder() if settings.embedder == "hash" else FastEmbedder(settings)
