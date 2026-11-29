from __future__ import annotations

import shutil
import threading
from dataclasses import dataclass
from typing import Any

import cv2
import numpy as np


@dataclass
class OcrLine:
    text: str
    confidence: float
    box: list[list[float]]

    @property
    def height(self) -> float:
        ys = [p[1] for p in self.box]
        return max(ys) - min(ys)

    @property
    def top(self) -> float:
        return min(p[1] for p in self.box)

    def to_json(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "confidence": round(self.confidence, 4),
            "box": [[round(x, 1), round(y, 1)] for x, y in self.box],
        }


@dataclass
class OcrResult:
    engine: str
    rotation: int
    lines: list[OcrLine]

    @property
    def text(self) -> str:
        return "\n".join(line.text for line in self.lines)

    @property
    def quality(self) -> float:
        return sum(len(line.text) * line.confidence for line in self.lines)

    def to_json(self) -> dict[str, Any]:
        return {"engine": self.engine, "rotation": self.rotation, "text": self.text, "lines": [line.to_json() for line in self.lines]}


_rapid = None
_rapid_lock = threading.Lock()


def _rapidocr(image: np.ndarray) -> list[OcrLine]:
    global _rapid
    with _rapid_lock:
        if _rapid is None:
            from rapidocr_onnxruntime import RapidOCR

            _rapid = RapidOCR()
        result, _ = _rapid(image)
    lines = []
    for box, text, score in result or []:
        text = str(text).strip()
        if text:
            lines.append(OcrLine(text, float(score), [[float(x), float(y)] for x, y in box]))
    return lines


def _tesseract(image: np.ndarray) -> list[OcrLine]:
    import pytesseract

    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    data = pytesseract.image_to_data(gray, config="--oem 1 --psm 11", output_type=pytesseract.Output.DICT)
    grouped: dict[tuple[int, int, int], list[int]] = {}
    for index, word in enumerate(data["text"]):
        if word.strip() and float(data["conf"][index]) > 0:
            key = (data["block_num"][index], data["par_num"][index], data["line_num"][index])
            grouped.setdefault(key, []).append(index)
    lines = []
    for indices in grouped.values():
        x0 = min(data["left"][i] for i in indices)
        y0 = min(data["top"][i] for i in indices)
        x1 = max(data["left"][i] + data["width"][i] for i in indices)
        y1 = max(data["top"][i] + data["height"][i] for i in indices)
        text = " ".join(data["text"][i].strip() for i in indices)
        confidence = float(np.mean([float(data["conf"][i]) for i in indices])) / 100
        lines.append(OcrLine(text, confidence, [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]))
    return lines


def available_engines() -> list[str]:
    engines = []
    try:
        import rapidocr_onnxruntime  # noqa: F401

        engines.append("rapidocr")
    except ImportError:
        pass
    try:
        import pytesseract  # noqa: F401

        if shutil.which("tesseract"):
            engines.append("tesseract")
    except ImportError:
        pass
    return engines


def _run(engine: str, image: np.ndarray) -> list[OcrLine]:
    return _rapidocr(image) if engine == "rapidocr" else _tesseract(image)


def read_card(image: np.ndarray, preferred: str = "rapidocr") -> OcrResult:
    """OCR a rectified card; also try 180 degrees when the first pass is weak."""
    engines = available_engines()
    if not engines:
        raise RuntimeError("no OCR engine installed (rapidocr-onnxruntime or tesseract)")
    engine = preferred if preferred in engines else engines[0]
    long_side = max(image.shape[:2])
    if long_side > 1600:
        scale = 1600 / long_side
        image = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    upright = OcrResult(engine, 0, _run(engine, image))
    confident = [line for line in upright.lines if line.confidence >= 0.8]
    if len(confident) >= 3 and upright.quality > 40:
        return upright
    flipped = OcrResult(engine, 180, _run(engine, cv2.rotate(image, cv2.ROTATE_180)))
    return flipped if flipped.quality > upright.quality * 1.2 else upright
