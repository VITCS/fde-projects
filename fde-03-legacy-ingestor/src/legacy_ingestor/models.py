"""The two shapes data takes inside the pipeline."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Unit:
    """One logical item from a source, after extraction and before chunking:
    a whole PDF, one customer entity card, one DB2 note."""

    source_id: str  # stable and unique, e.g. "pdf:2017/overdraft_memo.pdf", "custmast:00012345"
    kind: str  # "pdf" | "record" | "note"
    title: str
    text: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class Chunk:
    """What actually gets embedded and stored."""

    chunk_id: str  # deterministic (see store.point_id), so re-runs overwrite instead of duplicating
    source_id: str
    index: int
    text: str  # what the embedding model sees (with the contextual header)
    body: str  # the chunk without the header (what we show users)
    metadata: dict[str, Any] = field(default_factory=dict)
