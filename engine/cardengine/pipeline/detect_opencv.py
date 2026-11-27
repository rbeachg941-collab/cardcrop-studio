from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np

from .geometry import aspect_score, quad_from_contour, quad_metrics, quad_overlap

WORK_SIDE = 1024


@dataclass
class Candidate:
    quad: np.ndarray
    score: float
    method: str
    confidence: float
    detail: dict[str, float] = field(default_factory=dict)


def _edge_mask(gray: np.ndarray) -> np.ndarray:
    blurred = cv2.GaussianBlur(gray, (5, 5), 0)
    median = float(np.median(blurred))
    low, high = int(max(10, 0.66 * median)), int(min(255, 1.33 * median + 30))
    edges = cv2.Canny(blurred, low, high)
    edges = cv2.dilate(edges, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3)), iterations=2)
    edges = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9)))
    filled = edges.copy()
    contours, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    cv2.drawContours(filled, contours, -1, 255, thickness=cv2.FILLED)
    return filled


def _background_mask(image: np.ndarray) -> np.ndarray:
    """Foreground = pixels far (in Lab) from the colour of the photo border."""
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB).astype(np.float32)
    h, w = lab.shape[:2]
    band = max(4, min(h, w) // 40)
    border = np.concatenate(
        [lab[:band].reshape(-1, 3), lab[-band:].reshape(-1, 3), lab[:, :band].reshape(-1, 3), lab[:, -band:].reshape(-1, 3)]
    )
    background = np.median(border, axis=0)
    spread = np.percentile(np.linalg.norm(border - background, axis=1), 90)
    distance = np.linalg.norm(lab - background, axis=2)
    threshold = max(18.0, spread * 1.8)
    mask = (distance > threshold).astype(np.uint8) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15)))
    return mask


def _threshold_mask(gray: np.ndarray) -> np.ndarray:
    _, otsu = cv2.threshold(cv2.GaussianBlur(gray, (7, 7), 0), 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    border_mean = np.mean(np.concatenate([otsu[0], otsu[-1], otsu[:, 0], otsu[:, -1]]))
    if border_mean > 127:
        otsu = 255 - otsu
    return cv2.morphologyEx(otsu, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (11, 11)))


def _multi_edges(image: np.ndarray) -> np.ndarray:
    """Thin edges from lightness, saturation and colour so sleeved cards on busy
    backgrounds still close into a contour; kept nested (RETR_LIST) by the caller."""
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    combined = np.zeros(image.shape[:2], np.uint8)
    for channel in (lab[:, :, 0], hsv[:, :, 1], lab[:, :, 1], lab[:, :, 2]):
        blurred = cv2.bilateralFilter(channel, 7, 40, 7)
        median = float(np.median(blurred))
        edges = cv2.Canny(blurred, int(max(8, 0.5 * median)), int(min(255, max(40, 1.2 * median))))
        combined |= edges
    return cv2.morphologyEx(combined, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5)))


def _candidates_from_mask(mask: np.ndarray, source: str, image_area: float, nested: bool = False) -> list[Candidate]:
    mode = cv2.RETR_LIST if nested else cv2.RETR_EXTERNAL
    contours, _ = cv2.findContours(mask, mode, cv2.CHAIN_APPROX_NONE)
    out: list[Candidate] = []
    for contour in contours:
        area = cv2.contourArea(contour)
        fraction = area / image_area
        if fraction < 0.02 or fraction > 0.97:
            continue
        quad, rectangularity = quad_from_contour(contour)
        metrics = quad_metrics(quad)
        if metrics.keystone > 1.6:
            continue
        aspect = aspect_score(quad)
        size = min(1.0, fraction / 0.15)
        score = 0.45 * rectangularity + 0.4 * aspect + 0.15 * size
        out.append(
            Candidate(
                quad=quad,
                score=float(score),
                method="opencv",
                confidence=float(score),
                detail={"rectangularity": rectangularity, "aspect": aspect, "area_fraction": fraction, "mask": source},
            )
        )
    return out


def detect_cards_opencv(image: np.ndarray, max_cards: int = 24) -> list[Candidate]:
    h, w = image.shape[:2]
    scale = WORK_SIDE / max(h, w) if max(h, w) > WORK_SIDE else 1.0
    small = cv2.resize(image, (round(w * scale), round(h * scale)), interpolation=cv2.INTER_AREA) if scale != 1.0 else image
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    area = float(small.shape[0] * small.shape[1])
    candidates: list[Candidate] = []
    for name, mask in (
        ("background", _background_mask(small)),
        ("edges", _edge_mask(gray)),
        ("otsu", _threshold_mask(gray)),
    ):
        candidates.extend(_candidates_from_mask(mask, name, area))
    candidates.extend(_candidates_from_mask(_multi_edges(small), "nested-edges", area, nested=True))
    candidates.sort(key=lambda c: c.score, reverse=True)
    kept: list[Candidate] = []
    for candidate in candidates:
        if candidate.score < 0.55:
            continue
        clash = next((i for i, other in enumerate(kept) if quad_overlap(candidate.quad, other.quad) > 0.6), None)
        if clash is not None:
            other = kept[clash]
            # The card outline beats its own inner art frame when both look rectangular.
            if quad_metrics(candidate.quad).area > 1.15 * quad_metrics(other.quad).area and candidate.score >= 0.9 * other.score:
                kept[clash] = candidate
            continue
        kept.append(candidate)
        if len(kept) >= max_cards:
            break
    for candidate in kept:
        candidate.quad = (candidate.quad / scale).astype(np.float32)
    return kept
