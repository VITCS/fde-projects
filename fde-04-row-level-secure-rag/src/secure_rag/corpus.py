"""Reading source documents and their security labels, and cutting them into chunks.

A document is Markdown with a front-matter header:

    ---
    id: falcon-term-sheet
    title: Project Falcon: Draft Term Sheet
    owner: corpdev
    classification: restricted
    acl: group:deal-falcon
    deny: group:research
    ---
    ## Purchase price
    ...
    ## Retention pool {classification=restricted acl=group:exec}

In real life these labels come from the source system (SharePoint permissions,
Confluence space restrictions, Google Drive sharing, a DMS matter wall), synced by
a connector. Here they're in the file so you can read and change them.

Everything here FAILS LOUDLY. A typo in a security label must stop ingestion, never
silently make a secret section public.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .config import LEVELS

INGEST_VERSION = "1"   # bump when chunking changes: every document is re-ingested
PRINCIPAL = re.compile(r"^(user|group):[a-z0-9][a-z0-9._-]*$")
DOC_ID = re.compile(r"^[a-z0-9][a-z0-9-]*$")
REQUIRED = ("id", "title", "owner", "classification", "acl")
ALLOWED_KEYS = set(REQUIRED) | {"deny", "embargo_until"}
FRONT_MATTER = re.compile(r"\A---\n(.*?)\n---\n", re.S)
LABEL = re.compile(r"\s*\{([^}]*)\}\s*$")   # "## Heading {classification=confidential acl=group:hr}"


class LabelError(ValueError):
    """A document's security labels are missing, malformed or unknown."""


@dataclass
class Section:
    heading: str | None
    text: str
    classification: int = 0                       # can only RAISE the document's level
    acl: list[str] = field(default_factory=list)  # extra allow-list: reader must ALSO match this


@dataclass
class SourceDoc:
    id: str
    title: str
    owner: str
    classification: int
    acl: list[str]
    deny: list[str]
    embargo_until: datetime | None
    source_uri: str
    sections: list[Section]
    content_hash: str

    def principals(self) -> set[str]:
        """Every principal named anywhere in this document's labels (checked against the directory)."""
        names = set(self.acl) | set(self.deny)
        for s in self.sections:
            names |= set(s.acl)
        return names


@dataclass
class ChunkDraft:
    ordinal: int
    section: str | None
    content: str
    section_classification: int
    section_acl: list[str]


def _principals(value: str, where: str) -> list[str]:
    items = [p.strip() for p in value.split(",") if p.strip()]
    for p in items:
        if not PRINCIPAL.match(p):
            raise LabelError(f"{where}: '{p}' is not a principal (expected user:name or group:name)")
    return sorted(set(items))


def _level(value: str, where: str) -> int:
    if value not in LEVELS:
        raise LabelError(f"{where}: classification '{value}' is not one of {', '.join(LEVELS)}")
    return LEVELS[value]


def parse_label(text: str, where: str) -> tuple[int, list[str]]:
    """'classification=confidential acl=group:hr,group:exec' -> (2, ['group:exec', 'group:hr'])."""
    level, acl = 0, []
    for part in text.split():
        key, sep, value = part.partition("=")
        if not sep or not value:
            raise LabelError(f"{where}: bad label '{part}' (expected key=value)")
        if key == "classification":
            level = _level(value, where)
        elif key == "acl":
            acl = _principals(value, where)
        else:
            raise LabelError(f"{where}: unknown label key '{key}'")   # "clasification=" must not pass
    return level, acl


def split_sections(body: str, where: str) -> list[Section]:
    sections: list[Section] = []
    current = Section(heading=None, text="")
    for line in body.splitlines():
        if line.startswith("# "):
            continue                                  # the document title; we have it in front matter
        if line.startswith("## "):
            if current.text.strip() or current.heading:
                sections.append(current)
            heading = line[3:].strip()
            level, acl = 0, []
            label = LABEL.search(heading)
            if label:
                level, acl = parse_label(label.group(1), f"{where} ## {heading}")
                heading = heading[: label.start()].strip()
            current = Section(heading=heading, text="", classification=level, acl=acl)
        else:
            current.text += line + "\n"
    if current.text.strip() or current.heading:
        sections.append(current)
    for s in sections:
        s.text = s.text.strip()
    return [s for s in sections if s.text]


def parse_document(path: Path) -> SourceDoc:
    raw = path.read_bytes()
    text = raw.decode("utf-8")
    m = FRONT_MATTER.match(text)
    if not m:
        raise LabelError(f"{path.name}: no front matter (every document needs security labels)")
    meta: dict[str, str] = {}
    for line in m.group(1).splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, sep, value = line.partition(":")
        key = key.strip()
        if not sep or key not in ALLOWED_KEYS:
            raise LabelError(f"{path.name}: unknown front-matter line '{line}'")
        meta[key] = value.strip()
    missing = [k for k in REQUIRED if not meta.get(k)]
    if missing:
        raise LabelError(f"{path.name}: missing {', '.join(missing)}")
    if not DOC_ID.match(meta["id"]):
        raise LabelError(f"{path.name}: bad id '{meta['id']}'")
    # A copied file that kept the old id would silently OVERWRITE the original's labels.
    if meta["id"] != path.stem:
        raise LabelError(f"{path.name}: id '{meta['id']}' must match the file name '{path.stem}'")

    embargo = None
    if meta.get("embargo_until"):
        embargo = datetime.fromisoformat(meta["embargo_until"])
        if embargo.tzinfo is None:
            raise LabelError(f"{path.name}: embargo_until needs a timezone, e.g. 2027-01-28T21:05:00+00:00")

    acl = _principals(meta["acl"], path.name)
    if not acl:
        raise LabelError(f"{path.name}: acl is empty (nobody could read it; did you mean that?)")

    return SourceDoc(
        id=meta["id"],
        title=meta["title"],
        owner=meta["owner"],
        classification=_level(meta["classification"], path.name),
        acl=acl,
        deny=_principals(meta.get("deny", ""), path.name),
        embargo_until=embargo,
        source_uri=f"corpus/docs/{path.name}",
        sections=split_sections(text[m.end():], path.name),
        content_hash=hashlib.sha256(raw + INGEST_VERSION.encode()).hexdigest(),
    )


def load_corpus(docs_dir: Path) -> list[SourceDoc]:
    docs = [parse_document(p) for p in sorted(docs_dir.glob("*.md"))]
    seen: set[str] = set()
    for d in docs:
        if d.id in seen:
            raise LabelError(f"duplicate document id '{d.id}'")
        seen.add(d.id)
    return docs


_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"(])")


def chunk_document(doc: SourceDoc, max_chars: int = 900) -> list[ChunkDraft]:
    """Never mix sections in one chunk: a chunk carries exactly one section's labels.

    Paragraphs are packed up to `max_chars`; an over-long paragraph is split at sentences."""
    drafts: list[ChunkDraft] = []
    for section in doc.sections:
        pieces: list[str] = []
        for para in re.split(r"\n\s*\n", section.text):
            para = " ".join(para.split())
            if len(para) <= max_chars:
                pieces.append(para)
            else:
                buf = ""
                for sentence in _SENTENCE_END.split(para):
                    if buf and len(buf) + len(sentence) + 1 > max_chars:
                        pieces.append(buf)
                        buf = ""
                    buf = f"{buf} {sentence}".strip()
                if buf:
                    pieces.append(buf)
        buf = ""
        for piece in pieces:
            if buf and len(buf) + len(piece) + 2 > max_chars:
                drafts.append(ChunkDraft(len(drafts), section.heading, buf, section.classification, section.acl))
                buf = ""
            buf = f"{buf}\n\n{piece}".strip()
        if buf:
            drafts.append(ChunkDraft(len(drafts), section.heading, buf, section.classification, section.acl))
    return drafts


def embedding_text(doc: SourceDoc, chunk: ChunkDraft) -> str:
    """What we embed: a contextual header + the chunk. Helps retrieval of short chunks."""
    header = doc.title + (f" > {chunk.section}" if chunk.section else "")
    return f"{header}\n{chunk.content}"
