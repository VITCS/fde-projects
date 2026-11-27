"""OCR for scanned pages: clean the image first, then read it, and MEASURE how sure we are.

Tesseract is only as good as the image you give it. Typical scan problems and fixes:
  grey/uneven paper  -> background normalisation (divide by a blurred copy)
  speckles           -> median blur
  tilted page        -> deskew (projection-profile search)
  sideways page      -> orientation detection (Tesseract OSD), only when needed
  soft grey text     -> Otsu binarisation (pure black on pure white)
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import cv2
import numpy as np
import pytesseract


@dataclass
class OcrResult:
    text: str
    confidence: float  # mean word confidence 0-100
    words: int
    skew_degrees: float
    rotated: int  # 0/90/180/270 applied by orientation detection


def normalize_background(gray: np.ndarray) -> np.ndarray:
    """Remove shadows, yellowed paper and uneven lighting: estimate the background
    by blurring away the text, then divide the page by it."""
    background = cv2.medianBlur(cv2.dilate(gray, np.ones((7, 7), np.uint8)), 21)
    return cv2.divide(gray, background, scale=255)


def estimate_skew(gray: np.ndarray, max_angle: float = 6.0) -> float:
    """Projection-profile deskew: when a page is straight, summing ink per row gives
    sharp peaks (text lines) and valleys (gaps). Try angles and keep the sharpest.
    Coarse-to-fine search on a downscaled copy keeps it fast: ~35 tries instead of 120."""
    scale = 1000 / max(gray.shape)
    small = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else gray
    _, ink = cv2.threshold(small, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    h, w = ink.shape
    center = (w / 2, h / 2)

    def sharpness(angle: float) -> float:
        m = cv2.getRotationMatrix2D(center, angle, 1.0)
        rotated = cv2.warpAffine(ink, m, (w, h), flags=cv2.INTER_NEAREST)
        rows = rotated.sum(axis=1, dtype=np.float64)
        return float(np.sum(np.diff(rows) ** 2))

    best = max(np.arange(-max_angle, max_angle + 0.01, 1.0), key=sharpness)
    best = max(np.arange(best - 1.0, best + 1.01, 0.1), key=sharpness)
    return round(float(best), 2)


def rotate(gray: np.ndarray, angle: float) -> np.ndarray:
    if abs(angle) < 0.05:
        return gray
    h, w = gray.shape
    m = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    return cv2.warpAffine(gray, m, (w, h), flags=cv2.INTER_LINEAR, borderValue=255)


def preprocess(gray: np.ndarray) -> tuple[np.ndarray, float]:
    flat = normalize_background(gray)
    clean = cv2.medianBlur(flat, 3)  # kills salt-and-pepper speckles, keeps letter edges
    angle = estimate_skew(clean)
    straight = rotate(clean, angle)
    _, binary = cv2.threshold(straight, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    return binary, angle


def tesseract(image: np.ndarray, lang: str = "eng", psm: int = 3) -> tuple[str, float, int]:
    """Run Tesseract and rebuild the text from its word boxes, so we also get confidence.
    --oem 1 = LSTM engine; --psm 3 = automatic page segmentation."""
    data = pytesseract.image_to_data(
        image, lang=lang, config=f"--oem 1 --psm {psm} -c preserve_interword_spaces=1",
        output_type=pytesseract.Output.DICT,
    )
    lines: dict[tuple, list[str]] = {}
    confs: list[float] = []
    for i, word in enumerate(data["text"]):
        if not word.strip():
            continue
        key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
        lines.setdefault(key, []).append(word)
        if float(data["conf"][i]) >= 0:
            confs.append(float(data["conf"][i]))
    out, prev_par = [], None
    for (block, par, _), words in lines.items():
        if prev_par is not None and (block, par) != prev_par:
            out.append("")  # paragraph break
        out.append(" ".join(words))
        prev_par = (block, par)
    return "\n".join(out), (float(np.mean(confs)) if confs else 0.0), len(confs)


def detect_orientation(gray: np.ndarray) -> int:
    """Tesseract OSD: how many degrees to rotate to make text upright. It's slow, so
    we only call it when normal OCR came back with low confidence."""
    try:
        osd = pytesseract.image_to_osd(gray, config="--psm 0")
        m = re.search(r"Rotate: (\d+)", osd)
        return int(m.group(1)) if m else 0
    except pytesseract.TesseractError:
        return 0  # too little text to decide


def ocr_page(gray: np.ndarray, lang: str = "eng", low_confidence: float = 70.0) -> OcrResult:
    image, angle = preprocess(gray)
    text, conf, words = tesseract(image, lang)
    rotated = 0
    if conf < low_confidence or words < 20:
        turn = detect_orientation(gray)
        if turn:
            k = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}[turn]
            image2, angle2 = preprocess(cv2.rotate(gray, k))
            text2, conf2, words2 = tesseract(image2, lang)
            if conf2 > conf:
                text, conf, words, angle, rotated = text2, conf2, words2, angle2, turn
    return OcrResult(text=text, confidence=round(conf, 1), words=words, skew_degrees=angle, rotated=rotated)
