"""Cleaning extracted text. Each function fixes one specific, common artefact.

Order matters: unicode -> per-page fixes -> cross-page header/footer removal -> reflow.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter

_REPLACEMENTS = str.maketrans({
    "‘": "'", "’": "'", "“": '"', "”": '"',  # smart quotes
    "–": "-", "—": "-", "−": "-",  # en/em dash, minus sign
    " ": " ", "­": "",  # non-breaking space, soft hyphen
    "•": "-", "●": "-",  # bullets
})
_PAGE_NUMBER = re.compile(r"^\s*(page\s*\d+(\s*(of|/)\s*\d+)?|-\s*\d+\s*-|\d+\s*/\s*\d+)\s*$", re.I)


def normalize_unicode(text: str) -> str:
    """NFKC folds look-alikes: the 'ﬁ' ligature -> 'fi', full-width digits -> 0-9."""
    text = unicodedata.normalize("NFKC", text).translate(_REPLACEMENTS)
    return "".join(c for c in text if c in "\n\t" or unicodedata.category(c)[0] != "C")


def dehyphenate(text: str) -> str:
    """'pro-\\ncessing' -> 'processing' (line-end hyphenation from typesetting).
    Only joins when the next line starts lowercase, so 'Jean-\\nPaul' style is kept."""
    return re.sub(r"(\w)-\n\s*([a-z])", r"\1\2", text)


_DIGITISH = re.compile(r"\b[\dOolISB$.,/-]*\d[\dOolISB$.,/-]*\b")
_OCR_DIGIT_FIX = str.maketrans({"O": "0", "o": "0", "l": "1", "I": "1", "S": "5", "B": "8"})


def fix_ocr_digits(text: str) -> str:
    """OCR confuses O/0, l/1, S/5 INSIDE numbers ('$2,5O0', '2O17'). Fix only tokens
    that are already mostly digits, so real words are never touched."""
    def fix(m: re.Match) -> str:
        tok = m.group(0)
        digits = sum(c.isdigit() for c in tok)
        letters = sum(c.isalpha() for c in tok)
        return tok.translate(_OCR_DIGIT_FIX) if digits >= 2 and letters <= digits // 2 + 1 else tok
    return _DIGITISH.sub(fix, text)


def _line_signature(line: str) -> str:
    return re.sub(r"\d+", "#", re.sub(r"\s+", " ", line.strip().lower()))


def remove_headers_footers(pages: list[str], zone: int = 3, min_share: float = 0.5) -> list[str]:
    """Lines that repeat at the top/bottom of most pages ('ACME BANK - CONFIDENTIAL',
    'Page 3 of 9') are page furniture, not content. Digits are masked before counting,
    so 'Page 2' and 'Page 3' count as the same line."""
    if len(pages) < 2:
        return [ "\n".join(l for l in p.splitlines() if not _PAGE_NUMBER.match(l)) for p in pages]
    counts: Counter[str] = Counter()
    for p in pages:
        lines = [l for l in p.splitlines() if l.strip()]
        z = max(1, min(zone, len(lines) // 4))  # short pages: don't let the zones swallow the body
        counts.update({_line_signature(l) for l in lines[:z] + lines[-z:]})
    threshold = max(2, int(len(pages) * min_share + 0.5))
    furniture = {sig for sig, n in counts.items() if n >= threshold}
    return ["\n".join(l for l in p.splitlines()
                      if _line_signature(l) not in furniture and not _PAGE_NUMBER.match(l)) for p in pages]


def reflow(text: str) -> str:
    """Join lines that were only broken for page width, keep real paragraphs,
    list items, headings and table rows on their own lines."""
    out: list[str] = []
    for line in text.splitlines():
        s = line.strip()
        if not s:
            if out and out[-1] != "":
                out.append("")
            continue
        structural = s.startswith(("|", "-", "*")) or re.match(r"^(\d+[.)]|[A-Z][.)])\s", s) or (s.isupper() and len(s) < 80)
        prev = out[-1] if out else ""
        joinable = prev and prev != "" and not prev.startswith("|") and not (prev.isupper() and len(prev) < 80) \
            and not prev.endswith((".", ":", "?", "!", ";")) and not structural
        if joinable:
            out[-1] = f"{prev} {s}"
        else:
            out.append(s)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


def clean_pages(pages: list[str], ocr_pages: set[int] | None = None) -> str:
    """Full cleaning for one document. `ocr_pages` = indexes of pages that came from
    OCR; only those get the digit fixes (never 'correct' a born-digital page)."""
    ocr_pages = ocr_pages or set()
    fixed = []
    for i, p in enumerate(pages):
        p = dehyphenate(normalize_unicode(p))
        if i in ocr_pages:
            p = fix_ocr_digits(p)
        fixed.append(p)
    fixed = remove_headers_footers(fixed)
    return "\n\n".join(reflow(p) for p in fixed if p.strip())
