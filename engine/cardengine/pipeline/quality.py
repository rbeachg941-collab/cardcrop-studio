from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np

from .geometry import quad_metrics
from .rectify import Detection

EBAY_MIN_LONG_SIDE = 500


@dataclass
class Check:
    name: str
    value: float | str | None
    status: str
    message: str


@dataclass
class QualityReport:
    status: str
    checks: list[Check] = field(default_factory=list)

    @property
    def reasons(self) -> list[str]:
        return [c.message for c in self.checks if c.status != "pass"]

    def to_json(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "reasons": self.reasons,
            "checks": [
                {
                    "name": c.name,
                    "value": round(c.value, 4) if isinstance(c.value, float) else c.value,
                    "status": c.status,
                    "message": c.message,
                }
                for c in self.checks
            ],
        }


def sharpness(gray: np.ndarray) -> float:
    """Variance of the Laplacian, measured at a fixed 1000 px long side."""
    scale = 1000 / max(gray.shape)
    if abs(scale - 1) > 0.01:
        gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def glare_fraction(image: np.ndarray) -> float:
    """Share of the card that is blown to pure white in every channel, in blobs."""
    clipped = np.all(image >= 250, axis=2).astype(np.uint8)
    clipped = cv2.morphologyEx(clipped, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))
    h, w = clipped.shape
    inset = clipped[h // 25 : h - h // 25, w // 25 : w - w // 25]
    return float(inset.mean())


def _grade(value: float, fail_below: float | None, review_below: float | None) -> str:
    if fail_below is not None and value < fail_below:
        return "fail"
    if review_below is not None and value < review_below:
        return "review"
    return "pass"


def assess(rectified: np.ndarray, enhanced: np.ndarray, detection: Detection) -> QualityReport:
    checks: list[Check] = []
    info = detection.to_json()

    if detection.fallback:
        checks.append(Check("detection", "none", "fail", "No card outline found; the full photo was used"))
    else:
        status = "pass" if detection.confidence >= 0.6 else "review"
        checks.append(
            Check(
                "detection_confidence",
                detection.confidence,
                status,
                f"Detection confidence {detection.confidence:.2f} via {detection.method}",
            )
        )
        if detection.agreement is not None:
            agree = "pass" if detection.agreement >= 0.8 or detection.confidence >= 0.8 else "review"
            checks.append(
                Check(
                    "detector_agreement",
                    detection.agreement,
                    agree,
                    f"OpenCV and YOLO outlines overlap {detection.agreement:.0%}"
                    + ("; kept the confident card-shaped outline" if agree == "pass" and detection.agreement < 0.8 else ""),
                )
            )

    aspect_error = float(info["aspect_error"])
    checks.append(
        Check(
            "aspect",
            aspect_error,
            "pass" if aspect_error <= 0.06 else ("review" if aspect_error <= 0.15 else "fail"),
            f"Detected outline is {aspect_error:.0%} off a 2.5x3.5 card",
        )
    )
    keystone = float(info["keystone"])
    checks.append(
        Check(
            "perspective",
            keystone,
            "pass" if keystone <= 1.2 else "review",
            f"Opposite edges differ by {keystone - 1:.0%} before rectification",
        )
    )

    long_side = float(max(enhanced.shape[:2]))
    metrics = quad_metrics(detection.quad)
    source_long = float(max(metrics.width, metrics.height))
    checks.append(
        Check(
            "resolution",
            source_long,
            "fail" if long_side < EBAY_MIN_LONG_SIDE or source_long < 400 else ("review" if source_long < 1000 else "pass"),
            f"Card spans {source_long:.0f} px on its long side in the original photo",
        )
    )

    gray = cv2.cvtColor(rectified, cv2.COLOR_BGR2GRAY)
    sharp = sharpness(gray)
    checks.append(Check("sharpness", sharp, _grade(sharp, 40, 120), f"Laplacian variance {sharp:.0f}"))

    mean_l = float(cv2.cvtColor(enhanced, cv2.COLOR_BGR2LAB)[:, :, 0].mean())
    exposure = "pass" if 55 <= mean_l <= 215 else ("review" if 35 <= mean_l <= 235 else "fail")
    checks.append(Check("exposure", mean_l, exposure, f"Mean lightness {mean_l:.0f}/255"))

    glare = glare_fraction(rectified)
    checks.append(
        Check(
            "glare",
            glare,
            "pass" if glare <= 0.015 else ("review" if glare <= 0.06 else "fail"),
            f"{glare:.1%} of the card is blown out by glare",
        )
    )

    statuses = {c.status for c in checks}
    overall = "fail" if "fail" in statuses else ("review" if "review" in statuses else "pass")
    return QualityReport(overall, checks)
