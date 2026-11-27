"""The vector store (Qdrant): idempotent writes and hybrid search.

* Deterministic IDs: point id = UUIDv5(source_id + chunk number). Re-running the
  pipeline OVERWRITES the same points instead of creating duplicates.
* Replace-by-source: when a document changes, delete all its old chunks first,
  so a shorter new version can't leave stale chunks behind.
* Hybrid search: dense and sparse results merged with Reciprocal Rank Fusion
  (RRF): score = sum(1 / (60 + rank)). Simple and robust, with no score scaling needed.
"""

from __future__ import annotations

import uuid
from typing import Any

from qdrant_client import QdrantClient, models

from .embed import Sparse
from .models import Chunk

_NS = uuid.UUID("6f1c8a52-9d3e-4c1b-8a7e-2b5d9f0e1a34")


def point_id(source_id: str, index: int) -> str:
    return str(uuid.uuid5(_NS, f"{source_id}#{index}"))


class VectorStore:
    def __init__(self, settings, dim: int):
        self.collection = settings.collection
        if settings.qdrant_url:
            self.client = QdrantClient(url=settings.qdrant_url)
        else:
            settings.qdrant_path.mkdir(parents=True, exist_ok=True)
            self.client = QdrantClient(path=str(settings.qdrant_path))  # embedded, no server
        if not self.client.collection_exists(self.collection):
            self.client.create_collection(
                self.collection,
                vectors_config={"dense": models.VectorParams(size=dim, distance=models.Distance.COSINE)},
                # BM25 needs IDF (how rare a word is across ALL chunks); Qdrant computes it.
                sparse_vectors_config={"bm25": models.SparseVectorParams(modifier=models.Modifier.IDF)},
            )
            if settings.qdrant_url:  # payload indexes make filtered search fast (server mode only)
                for key, schema in [("source_id", "keyword"), ("kind", "keyword"), ("year", "integer"), ("customer_id", "keyword")]:
                    self.client.create_payload_index(self.collection, key, field_schema=schema)

    def delete_source(self, source_id: str) -> None:
        self.client.delete(self.collection, points_selector=models.FilterSelector(filter=_match(source_id=source_id)))

    def upsert(self, chunks: list[Chunk], vectors: list[tuple[list[float], Sparse]]) -> None:
        points = [
            models.PointStruct(
                id=c.chunk_id,
                vector={"dense": d, "bm25": models.SparseVector(indices=s.indices, values=s.values)},
                payload={**c.metadata, "chunk_index": c.index, "body": c.body, "text": c.text},
            )
            for c, (d, s) in zip(chunks, vectors)
        ]
        for i in range(0, len(points), 256):  # bounded request size
            self.client.upsert(self.collection, points=points[i:i + 256])

    def search(self, query: tuple[list[float], Sparse], k: int = 5, mode: str = "hybrid", **filters: Any):
        dense, sparse = query
        flt = _match(**filters) if filters else None
        sparse_q = models.SparseVector(indices=sparse.indices, values=sparse.values)
        if mode == "dense":
            res = self.client.query_points(self.collection, query=dense, using="dense", limit=k, query_filter=flt, with_payload=True)
        elif mode == "sparse":
            res = self.client.query_points(self.collection, query=sparse_q, using="bm25", limit=k, query_filter=flt, with_payload=True)
        else:
            res = self.client.query_points(
                self.collection,
                prefetch=[
                    models.Prefetch(query=dense, using="dense", limit=max(20, k * 4), filter=flt),
                    models.Prefetch(query=sparse_q, using="bm25", limit=max(20, k * 4), filter=flt),
                ],
                query=models.FusionQuery(fusion=models.Fusion.RRF),
                limit=k,
                with_payload=True,
            )
        return res.points

    def count(self) -> int:
        return self.client.count(self.collection).count

    def close(self) -> None:
        self.client.close()


def _match(**filters: Any) -> models.Filter:
    return models.Filter(must=[models.FieldCondition(key=k, match=models.MatchValue(value=v)) for k, v in filters.items() if v is not None])
