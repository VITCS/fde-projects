"""Cleaning, PII, dedup, chunking, dates, record serialisation, the DB2 reader."""

import sqlite3

import pytest

from legacy_ingestor.chunking import approx_tokens, chunk_text, chunk_unit, split_sentences
from legacy_ingestor.clean import clean_pages, dehyphenate, fix_ocr_digits, normalize_unicode, remove_headers_footers
from legacy_ingestor.dedup import MinHasher, content_hash, near_duplicate_pairs
from legacy_ingestor.metadata import detect_date
from legacy_ingestor.models import Unit
from legacy_ingestor.pii import Redactor, luhn_ok
from legacy_ingestor.records import both_forms, parse_cyymmdd, parse_yyyymmdd
from legacy_ingestor.sources.db2 import TableSpec, iter_rows


# ------------------------------------------------------------------ cleaning
def test_unicode_and_hyphenation():
    assert normalize_unicode("ﬁnancial “policy” – ok") == 'financial "policy" - ok'
    assert dehyphenate("the pro-\ncessing fee") == "the processing fee"
    assert dehyphenate("Jean-\nPaul") == "Jean-\nPaul"  # capital after: a real hyphenated name


def test_ocr_digit_fixes_only_touch_numbers():
    assert fix_ocr_digits("fee of $2,5O0 since 2O17") == "fee of $2,500 since 2017"
    assert fix_ocr_digits("Overdraft Lollipop") == "Overdraft Lollipop"


def test_headers_and_footers_removed():
    pages = [f"ACME BANK - INTERNAL\nReal content {i}\nmore text\nPage {i} of 3" for i in range(1, 4)]
    cleaned = remove_headers_footers(pages)
    assert all("ACME BANK" not in p and "Page" not in p and "Real content" in p for p in cleaned)


def test_reflow_joins_wrapped_lines():
    text = clean_pages(["1. POLICY\nThe fee is charged when the\naccount is overdrawn.\n\nNext paragraph."])
    assert "The fee is charged when the account is overdrawn." in text and "1. POLICY" in text


# ------------------------------------------------------------------------ PII
def test_pii_pseudonyms_are_consistent_and_luhn_checked():
    r = Redactor("k")
    out = r.redact("SSN 123-45-6789, again 123-45-6789. Card 4111 1111 1111 1111, ref 1234 5678 9012 3456, a@b.com")
    tokens = [t for t in out.split() if t.startswith("[SSN#")]
    assert len(tokens) == 2 and tokens[0].rstrip(",.") == tokens[1].rstrip(",.")  # same person -> same token
    assert "[CARD#" in out and "1234 5678 9012 3456" in out  # fails Luhn -> not a card -> kept
    assert "[EMAIL#" in out and "123-45-6789" not in out
    assert luhn_ok("4111111111111111") and not luhn_ok("4111111111111112")


# ---------------------------------------------------------------------- dedup
def test_near_duplicates_found_unrelated_not():
    base = " ".join(f"word{i}" for i in range(300))
    noisy = base.replace("word10 ", "w0rd10 ").replace("word200", "word2OO")  # OCR-style noise
    other = " ".join(f"other{i}" for i in range(300))
    h = MinHasher()
    pairs = near_duplicate_pairs({"a": h.signature(base), "b": h.signature(noisy), "c": h.signature(other)})
    assert [(x, y) for x, y, _ in pairs] == [("a", "b")]
    assert content_hash("Hello,  World!") == content_hash("hello world")


# ------------------------------------------------------------------- chunking
def test_chunks_respect_budget_and_overlap():
    body = " ".join(f"Sentence number {i} explains a rule about fees." for i in range(80))
    chunks = chunk_text(f"3. POLICY\n{body}", max_tokens=100, overlap_tokens=20)
    assert len(chunks) > 3 and all(approx_tokens(c) <= 100 for _, c in chunks)
    first_last = split_sentences(chunks[0][1])[-1]
    assert chunks[1][1].startswith(first_last)  # overlap carries the boundary sentence
    assert all(h == "3. POLICY" for h, _ in chunks)


def test_tables_split_by_rows_with_header_repeated():
    table = "| Item | Fee |\n|---|---|\n" + "\n".join(f"| item {i} | ${i}.00 |" for i in range(60))
    chunks = chunk_text(table, max_tokens=80)
    assert len(chunks) > 1 and all(c.startswith("| Item | Fee |") for _, c in chunks)


def test_contextual_header():
    unit = Unit("pdf:x.pdf", "pdf", "Overdraft Fee Schedule", "3. POLICY\nThe fee is $35.", {"date": "2015-01-12"})
    [c] = chunk_unit(unit)
    assert c.text.startswith("Overdraft Fee Schedule | 2015-01-12 | 3. Policy") and c.body == "The fee is $35."


# --------------------------------------------------------- dates and records
def test_legacy_dates():
    assert str(parse_yyyymmdd(20170302)) == "2017-03-02"
    assert parse_yyyymmdd(0) is None and parse_yyyymmdd(20171345) is None
    assert str(parse_cyymmdd(1170302)) == "2017-03-02" and str(parse_cyymmdd(990302)) == "1999-03-02"
    assert str(detect_date("Memo\nDate: March 3, 2016\n...")) == "2016-03-03"
    assert str(detect_date("no date here", "scan_2019_final.pdf")) == "2019-01-01"


def test_both_forms_keeps_raw_codes():
    assert both_forms("NSF CHG RETURNED CHK 1043") == "Non-sufficient funds charge returned check 1043 (original: NSF CHG RETURNED CHK 1043)"


# ------------------------------------------------------------------------ DB2
@pytest.fixture
def notes_db():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE NOTES (ID INTEGER, TXT TEXT, TS TEXT)")
    conn.executemany("INSERT INTO NOTES VALUES (?,?,?)", [(i, f"note {i}", f"2024-01-{i:02d}") for i in range(1, 26)])
    return conn


def test_keyset_pagination_and_watermark(notes_db):
    spec = TableSpec("NOTES", "ID", ["ID", "TXT", "TS"], updated_column="TS")
    assert [r["ID"] for r in iter_rows(notes_db, spec, dialect="sqlite", batch_size=7)] == list(range(1, 26))
    newer = list(iter_rows(notes_db, spec, dialect="sqlite", since="2024-01-20", batch_size=7))
    assert [r["ID"] for r in newer] == [21, 22, 23, 24, 25]


def test_sql_identifiers_are_validated(notes_db):
    with pytest.raises(ValueError):
        list(iter_rows(notes_db, TableSpec("NOTES; DROP TABLE NOTES", "ID", ["ID"]), dialect="sqlite"))
