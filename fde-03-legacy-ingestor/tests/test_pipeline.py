"""End to end: generate the messy archive, ingest it, check every promise, re-run it.
Uses the tiny HashEmbedder so the test is offline and fast (real OCR still runs)."""

import json
import shutil
from pathlib import Path

import pytest

from legacy_ingestor.config import Settings
from legacy_ingestor.pipeline import run
from legacy_ingestor.samples import generate

pytestmark = pytest.mark.skipif(shutil.which("tesseract") is None, reason="needs the tesseract binary")
COPYBOOKS = Path(__file__).resolve().parents[1] / "samples" / "copybooks"


@pytest.fixture(scope="module")
def settings(tmp_path_factory):
    root = tmp_path_factory.mktemp("legacy")
    s = Settings(raw_dir=root / "raw", out_dir=root / "out", qdrant_path=root / "qdrant", embedder="hash", workers=4)
    generate(s.raw_dir, COPYBOOKS)
    return s


def test_full_run_then_incremental_rerun(settings):
    quiet = lambda *_: None  # noqa: E731
    first = run(settings, log=quiet)
    c = first.counts
    assert c["indexed_pdf"] == 11  # 15 files - exact copy - re-scan - blank - corrupted
    assert c["pdf_duplicates"] == 2 and c["pdf_empty"] == 1 and len(first.failures) == 1
    assert {d["dropped"] for d in first.duplicates} == {"pdf:archive/COPY_OF_wire_cutoff_policy.pdf", "pdf:2019/scans/branch_cash_limits_rescan.pdf"}
    assert c["pages_ocr"] >= 8 and c["pages_text-layer"] >= 7
    assert c["indexed_record"] == 60 and c["indexed_note"] == 40
    assert c["pii_ssn"] == 2 and c["pii_card"] == 1
    assert len(first.data_quality) == 1  # the corrupted COMP-3 balance
    assert any(r["source_id"] == "pdf:misc/blank_scan.pdf" for r in first.review)
    sideways = [p for p in first.pages if p["source_id"] == "pdf:2020/payment_deferral_program.pdf"]
    assert sideways[0]["rotated"] == 90
    points = c["points_in_store"]

    second = run(settings, log=quiet)
    assert second.counts.get("indexed_pdf", 0) == 0 and second.counts["pdf_unchanged_skipped"] == 14  # only the corrupted file is retried
    assert second.counts["records_unchanged_skipped"] == 60
    assert second.counts["points_in_store"] == points  # idempotent: nothing duplicated

    report = json.loads((settings.out_dir / "report.json").read_text())
    assert report["counts"]["points_in_store"] == points
