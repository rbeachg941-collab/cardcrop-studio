from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from .detect_opencv import Candidate, detect_cards_opencv
from .geometry import CARD_RATIO, clamp_quad, order_quad, quad_iou, quad_metrics, quad_overlap
from .segment_yolo import get_segmenter

MAX_LONG_SIDE = 2400
MIN_LONG_SIDE = 700


@dataclass
class Detection:
    quad: np.ndarray
    method: str
    confidence: float
    agreement: float | None
    fallback: bool = False
    detail: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        metrics = quad_metrics(self.quad)
        return {
            "quad": [[round(float(x), 1), round(float(y), 1)] for x, y in self.quad],
            "method": self.method,
            "confidence": round(self.confidence, 4),
            "agreement": None if self.agreement is None else round(self.agreement, 4),
            "fallback": self.fallback,
            "aspect_ratio": round(metrics.ratio, 4),
            "aspect_error": round(metrics.aspect_error, 4),
            "keystone": round(metrics.keystone, 4),
            **{k: (round(v, 4) if isinstance(v, float) else v) for k, v in self.detail.items()},
        }


def detect_cards(image: np.ndarray, seg_model: Path, max_cards: int = 24) -> tuple[list[Detection], dict[str, Any]]:
    """Run OpenCV detection and YOLO segmentation, then fuse their quads."""
    h, w = image.shape[:2]
    opencv = detect_cards_opencv(image, max_cards)
    segmenter = get_segmenter(seg_model)
    yolo: list[Candidate] = segmenter.segment(image).candidates if segmenter else []
    report: dict[str, Any] = {
        "opencv_candidates": len(opencv),
        "yolo_candidates": len(yolo),
        "yolo_available": segmenter is not None,
    }

    detections: list[Detection] = []
    used_opencv: set[int] = set()
    for candidate in sorted(yolo, key=lambda c: c.score, reverse=True):
        best_index, best_iou = None, 0.0
        for index, other in enumerate(opencv):
            iou = quad_iou(candidate.quad, other.quad)
            # A printed card border nested inside a sleeve outline is the same card.
            if iou >= 0.65 and quad_overlap(candidate.quad, other.quad) >= 0.95:
                iou = max(iou, 0.85)
            if iou > best_iou:
                best_index, best_iou = index, iou
        chosen, method, confidence = candidate, "yolo-seg", candidate.confidence
        if best_index is not None and best_iou >= 0.8:
            used_opencv.add(best_index)
            partner = opencv[best_index]
            # Both saw the same card; keep whichever quad fits a card outline better.
            if partner.detail.get("rectangularity", 0) > candidate.detail.get("rectangularity", 0) + 0.02:
                chosen, method = partner, "opencv+yolo-seg"
            else:
                method = "yolo-seg+opencv"
        elif best_index is not None and quad_overlap(candidate.quad, opencv[best_index].quad) >= 0.6:
            partner = opencv[best_index]
            yolo_shape = candidate.detail.get("aspect", 0) * candidate.detail.get("rectangularity", 0)
            opencv_shape = partner.detail.get("aspect", 0) * partner.detail.get("rectangularity", 0)
            # Disagreement: trust the outline that actually has card proportions.
            if partner.score >= 0.7 and opencv_shape > yolo_shape + 0.25:
                used_opencv.add(best_index)
                chosen, method, confidence = partner, "opencv", partner.score
        if method == "yolo-seg" and candidate.confidence < 0.5:
            continue
        detections.append(
            Detection(
                quad=chosen.quad,
                method=method,
                confidence=confidence,
                agreement=best_iou if best_index is not None else 0.0,
                detail=dict(chosen.detail),
            )
        )

    allow_opencv_only = not yolo
    for index, candidate in enumerate(opencv):
        if index in used_opencv:
            continue
        if any(quad_iou(candidate.quad, d.quad) > 0.3 for d in detections):
            continue
        if allow_opencv_only or candidate.score >= 0.85:
            detections.append(
                Detection(
                    quad=candidate.quad,
                    method="opencv",
                    confidence=candidate.confidence,
                    agreement=None if segmenter is None else 0.0,
                    detail=dict(candidate.detail),
                )
            )

    if not detections:
        margin = 0.0
        full = np.array([[margin, margin], [w - 1, margin], [w - 1, h - 1], [margin, h - 1]], dtype=np.float32)
        detections.append(Detection(quad=full, method="full-frame", confidence=0.0, agreement=None, fallback=True))

    for detection in detections:
        detection.quad = clamp_quad(order_quad(detection.quad), w, h)
    detections = detections[:max_cards]
    detections.sort(key=lambda d: (round(float(d.quad[:, 1].mean()) / (h / 4)), float(d.quad[:, 0].mean())))
    return detections, report


def rectify(image: np.ndarray, quad: np.ndarray) -> np.ndarray:
    """Warp the quad to a flat card at exactly 5:7 (or 7:5 for horizontal cards)."""
    metrics = quad_metrics(quad)
    portrait = metrics.height >= metrics.width
    long_side = int(np.clip(round(max(metrics.width, metrics.height)), MIN_LONG_SIDE, MAX_LONG_SIDE))
    long_side -= long_side % 7
    short_side = long_side * 5 // 7
    out_w, out_h = (short_side, long_side) if portrait else (long_side, short_side)
    target = np.array([[0, 0], [out_w - 1, 0], [out_w - 1, out_h - 1], [0, out_h - 1]], dtype=np.float32)
    matrix = cv2.getPerspectiveTransform(quad.astype(np.float32), target)
    return cv2.warpPerspective(image, matrix, (out_w, out_h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)


__all__ = ["CARD_RATIO", "Detection", "detect_cards", "rectify"]
