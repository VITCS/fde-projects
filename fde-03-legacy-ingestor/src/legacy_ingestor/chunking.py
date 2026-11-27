"""Chunking: cutting documents into pieces that are small enough to embed precisely,
but big enough to still make sense on their own.

Techniques used (from cheapest to smartest):
  * token budget        - every chunk <= max_tokens (embedding models truncate silently!)
  * structure first     - split at section headings, then paragraphs, then sentences
  * atomic tables       - never cut a table mid-row; if a table is too big, split by
                          rows and REPEAT the header row in every piece
  * overlap             - the last sentence(s) of a chunk start the next one, so facts
                          on a boundary are findable from both sides
  * contextual header   - prefix each chunk with "doc title | date | section", so a
                          chunk saying "the fee is $35" still knows WHICH fee
"""

from __future__ import annotations

import re

from .models import Chunk, Unit

_HEADING = re.compile(r"^(?:\d+(?:\.\d+)*[.)]?\s+[A-Z][^\n]{2,80}|[A-Z][A-Z0-9 &/,'()-]{3,79}:?)$")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"(])")
_ABBREVIATIONS = ("Mr.", "Ms.", "Dr.", "No.", "St.", "Inc.", "Ltd.", "vs.", "e.g.", "i.e.", "U.S.")


def approx_tokens(text: str) -> int:
    """~1.3 tokens per English word for BERT-style tokenizers. Close enough for
    budgeting and 100x faster than running the real tokenizer on every split."""
    return int(len(text.split()) * 1.3) + 1


def split_sections(text: str) -> list[tuple[str, str]]:
    sections, heading, body = [], "", []
    for line in text.splitlines():
        if _HEADING.match(line.strip()) and not line.strip().startswith("|"):
            if body:
                sections.append((heading, "\n".join(body).strip()))
            heading, body = line.strip().rstrip(":"), []
        else:
            body.append(line)
    if body:
        sections.append((heading, "\n".join(body).strip()))
    return [(h, b) for h, b in sections if b]


def split_sentences(text: str) -> list[str]:
    """Split after . ! ? followed by a capital, then re-join pieces that only ended
    in an abbreviation ("No. 5", "U.S. Bank")."""
    out: list[str] = []
    for piece in _SENTENCE_END.split(text):
        piece = piece.strip()
        if not piece:
            continue
        if out and out[-1].endswith(_ABBREVIATIONS):
            out[-1] = f"{out[-1]} {piece}"
        else:
            out.append(piece)
    return out


def _blocks(section_body: str, max_tokens: int) -> list[str]:
    """Paragraphs and tables, each already small enough to fit."""
    out = []
    for para in re.split(r"\n\s*\n", section_body):
        para = para.strip()
        if not para:
            continue
        if para.startswith("|"):  # Markdown table
            rows = para.splitlines()
            header, rest = rows[:2], rows[2:]
            piece: list[str] = []
            for row in rest:
                if piece and approx_tokens("\n".join(header + piece + [row])) > max_tokens:
                    out.append("\n".join(header + piece))
                    piece = []
                piece.append(row)
            out.append("\n".join(header + piece))
        elif approx_tokens(para) <= max_tokens:
            out.append(para)
        else:  # a giant paragraph: fall back to sentences (and words, for run-ons)
            for sent in split_sentences(para):
                words = sent.split()
                step = int(max_tokens / 1.3)
                out.extend(" ".join(words[i:i + step]) for i in range(0, len(words), step))
    return out


def chunk_text(text: str, max_tokens: int = 220, overlap_tokens: int = 40) -> list[tuple[str, str]]:
    """Returns [(section_heading, chunk_body)] packed greedily under the budget."""
    chunks: list[tuple[str, str]] = []
    for heading, body in split_sections(text) or [("", text)]:
        current: list[str] = []
        for block in _blocks(body, max_tokens):
            if current and approx_tokens("\n\n".join(current + [block])) > max_tokens:
                chunks.append((heading, "\n\n".join(current)))
                # Overlap: carry the tail sentences of the previous chunk (never tables).
                tail: list[str] = []
                if not current[-1].startswith("|"):
                    for sent in reversed(split_sentences(current[-1])):
                        if approx_tokens(" ".join(tail + [sent])) > overlap_tokens:
                            break
                        tail.insert(0, sent)
                current = [" ".join(tail)] if tail else []
                if current and approx_tokens("\n\n".join(current + [block])) > max_tokens:
                    current = []
            current.append(block)
        if current:
            chunks.append((heading, "\n\n".join(current)))
    return chunks


def chunk_unit(unit: Unit, max_tokens: int = 220, overlap_tokens: int = 40) -> list[Chunk]:
    from .store import point_id  # local import: avoids a cycle

    date = unit.metadata.get("date") or "undated"
    chunks = []
    for i, (section, body) in enumerate(chunk_text(unit.text, max_tokens, overlap_tokens)):
        header = f"{unit.title} | {date}" + (f" | {section.title()}" if section else "")
        chunks.append(Chunk(
            chunk_id=point_id(unit.source_id, i),
            source_id=unit.source_id,
            index=i,
            text=f"{header}\n{body}",
            body=body,
            metadata={**unit.metadata, "kind": unit.kind, "title": unit.title, "section": section, "source_id": unit.source_id},
        ))
    return chunks
