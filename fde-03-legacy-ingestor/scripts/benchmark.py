"""Measure, don't guess: what does each OCR optimisation actually buy?

    uv run python scripts/benchmark.py        (after `uv run legacy-ingestor samples`)

1. Image preprocessing: OCR confidence and "did we read the key fact correctly?",
   raw page vs cleaned page.
2. Text layer vs OCR: seconds per page.
3. Parallel OCR: 1 worker vs N workers (with OMP_THREAD_LIMIT=1 per worker).
"""

import os
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pymupdf

from legacy_ingestor.sources.ocr import ocr_page, tesseract
from legacy_ingestor.sources.pdf import extract_pdf, worker_init

RAW = Path("data/raw/pdfs")
SCANS = {  # file -> a phrase that must survive OCR
    "2016/scans/wire_cutoff_policy.pdf": "4:30 PM",
    "2017/escrow_procedure_scan.pdf": "12 monthly payments",
    "2018/records/data_retention_standard_FAX.pdf": "seven years",
    "2020/payment_deferral_program.pdf": "180 days",
    "2023/fraud_alert_check_kiting.pdf": "five business days",
}


def has(fact: str, text: str) -> str:
    return "yes" if fact in " ".join(text.split()) else "NO"  # ignore line breaks


def warm(fn, *args, runs: int = 3) -> float:
    fn(*args)  # first call pays one-off start-up costs
    t = time.perf_counter()
    for _ in range(runs):
        fn(*args)
    return (time.perf_counter() - t) / runs


def plain_text(path: Path) -> str:
    with pymupdf.open(path) as doc:
        return doc[0].get_text()


def page_gray(path: Path, dpi: int = 300) -> np.ndarray:
    with pymupdf.open(path) as doc:
        pix = doc[0].get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY)
        return np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)


def main() -> None:
    print("1) Preprocessing: raw OCR vs cleaned OCR")
    print(f"   {'file':<48} {'raw conf':>8} {'fact':>5}   {'clean conf':>10} {'fact':>5}")
    for name, fact in SCANS.items():
        gray = page_gray(RAW / name)
        raw_text, raw_conf, _ = tesseract(gray)
        r = ocr_page(gray)
        print(f"   {name:<48} {raw_conf:>8.1f} {has(fact, raw_text):>5}   {r.confidence:>10.1f} {has(fact, r.text):>5}")

    print("\n2) One page, warm timings")
    text_only = warm(plain_text, RAW / "2024/complaint_handling_sla.pdf")
    with_tables = warm(extract_pdf, RAW / "2024/complaint_handling_sla.pdf")
    ocr = warm(extract_pdf, RAW / "2017/escrow_procedure_scan.pdf")
    print(f"   text layer only        {text_only * 1000:7.1f} ms")
    print(f"   text layer + tables    {with_tables * 1000:7.1f} ms")
    print(f"   OCR (300 DPI + clean)  {ocr * 1000:7.1f} ms   -> {ocr / text_only:.0f}x the plain text layer")

    files = [RAW / n for n in SCANS] * 3  # 15 OCR jobs
    print(f"\n3) Parallel OCR on {len(files)} scanned files")
    for workers in (1, os.cpu_count() or 4):
        t = time.perf_counter()
        with ProcessPoolExecutor(max_workers=workers, initializer=worker_init) as pool:
            list(pool.map(extract_pdf, files))
        print(f"   {workers:>2} worker(s): {time.perf_counter() - t:.1f}s")


if __name__ == "__main__":
    main()
