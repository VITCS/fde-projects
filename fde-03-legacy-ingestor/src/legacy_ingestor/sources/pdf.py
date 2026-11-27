"""PDF extraction: use the text layer when it's real, OCR only when it isn't.

The #1 optimisation in document ingestion. Measured on this project's samples
(scripts/benchmark.py): reading a text layer ~2 ms per page, OCR at 300 DPI with
clean-up ~700 ms per page, about 400x slower. Decide PER PAGE: archives mix typed
and scanned pages.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pymupdf

from .ocr import ocr_page


@dataclass
class PageResult:
    number: int  # 1-based
    text: str
    method: str  # "text-layer" | "ocr"
    confidence: float = 100.0
    skew_degrees: float = 0.0
    rotated: int = 0
    tables: int = 0


@dataclass
class PdfResult:
    path: str
    pages: list[PageResult] = field(default_factory=list)
    title: str = ""


def text_layer_is_usable(text: str, min_chars: int = 40) -> bool:
    """A page needs OCR if it has (almost) no text, or if its text layer is junk:
    broken font maps produce '(cid:12)' or mostly symbols."""
    t = text.strip()
    if len(t) < min_chars or "(cid:" in t:
        return False
    good = sum(c.isalnum() or c.isspace() or c in ".,;:%$()-/'\"" for c in t)
    return good / len(t) > 0.85


def _table_markdown(page: pymupdf.Page) -> tuple[list[tuple[float, str]], list[pymupdf.Rect]]:
    """Ruled tables -> Markdown rows (keeps the row/column structure that plain
    text extraction would scramble)."""
    found = page.find_tables()
    out, boxes = [], []
    for t in found.tables:
        rows = [r for r in t.extract() if any(c and c.strip() for c in r)]
        if len(rows) < 2:
            continue
        cells = [[(c or "").replace("\n", " ").strip() for c in r] for r in rows]
        md = ["| " + " | ".join(cells[0]) + " |", "|" + "---|" * len(cells[0])]
        md += ["| " + " | ".join(r) + " |" for r in cells[1:]]
        out.append((t.bbox[1], "\n".join(md)))
        boxes.append(pymupdf.Rect(t.bbox))
    return out, boxes


def _digital_page_text(page: pymupdf.Page) -> tuple[str, int]:
    tables, boxes = _table_markdown(page)
    blocks = []
    for x0, y0, x1, y1, text, *_ in page.get_text("blocks", sort=True):
        if any(pymupdf.Rect(x0, y0, x1, y1).intersects(b) for b in boxes):
            continue  # this text is inside a table: we already have it, structured
        blocks.append((y0, text.strip()))
    ordered = sorted(blocks + tables, key=lambda b: b[0])  # reading order: top to bottom
    return "\n\n".join(t for _, t in ordered if t), len(tables)


def extract_pdf(path: Path, dpi: int = 300, lang: str = "eng", low_confidence: float = 70.0) -> PdfResult:
    result = PdfResult(path=str(path))
    with pymupdf.open(path) as doc:
        result.title = (doc.metadata or {}).get("title") or Path(path).stem.replace("_", " ")
        for page in doc:
            raw = page.get_text("text", sort=True)
            if text_layer_is_usable(raw):
                text, n_tables = _digital_page_text(page)
                result.pages.append(PageResult(page.number + 1, text, "text-layer", tables=n_tables))
                continue
            # 300 DPI is Tesseract's sweet spot: lower loses small fonts, higher is just slower.
            pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY)
            gray = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)
            r = ocr_page(gray, lang=lang, low_confidence=low_confidence)
            result.pages.append(PageResult(page.number + 1, r.text, "ocr", r.confidence, r.skew_degrees, r.rotated))
    return result


def worker_init() -> None:
    """Each process gets ONE Tesseract thread. Without this, N processes x N OpenMP
    threads fight over the CPUs and parallel OCR gets SLOWER, not faster."""
    os.environ["OMP_THREAD_LIMIT"] = "1"
