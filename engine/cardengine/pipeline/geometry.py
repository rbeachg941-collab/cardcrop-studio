from __future__ import annotations

import math
from dataclasses import dataclass

import cv2
import numpy as np

CARD_RATIO = 7 / 5


def order_quad(points: np.ndarray) -> np.ndarray:
    """Return corners as top-left, top-right, bottom-right, bottom-left."""
    pts = np.asarray(points, dtype=np.float64).reshape(4, 2)
    center = pts.mean(axis=0)
    angles = np.arctan2(pts[:, 1] - center[1], pts[:, 0] - center[0])
    pts = pts[np.argsort(angles)]
    start = int(np.argmin(pts.sum(axis=1)))
    return np.roll(pts, -start, axis=0).astype(np.float32)


def side_lengths(quad: np.ndarray) -> tuple[float, float, float, float]:
    tl, tr, br, bl = quad
    return (
        float(np.linalg.norm(tr - tl)),
        float(np.linalg.norm(br - tr)),
        float(np.linalg.norm(br - bl)),
        float(np.linalg.norm(bl - tl)),
    )


@dataclass(frozen=True)
class QuadMetrics:
    width: float
    height: float
    ratio: float
    aspect_error: float
    keystone: float
    area: float


def quad_metrics(quad: np.ndarray) -> QuadMetrics:
    top, right, bottom, left = side_lengths(quad)
    width = (top + bottom) / 2
    height = (left + right) / 2
    ratio = max(width, height) / max(1e-6, min(width, height))
    keystone = max(max(top, bottom) / max(1e-6, min(top, bottom)), max(left, right) / max(1e-6, min(left, right)))
    area = float(abs(cv2.contourArea(quad.astype(np.float32))))
    return QuadMetrics(width, height, ratio, abs(ratio - CARD_RATIO) / CARD_RATIO, keystone, area)


def aspect_score(quad: np.ndarray) -> float:
    ratio = quad_metrics(quad).ratio
    return math.exp(-(((ratio - CARD_RATIO) / 0.12) ** 2))


def _line_from_points(points: np.ndarray) -> tuple[np.ndarray, np.ndarray] | None:
    if len(points) < 2:
        return None
    vx, vy, x0, y0 = cv2.fitLine(points.astype(np.float32), cv2.DIST_HUBER, 0, 0.01, 0.01).flatten()
    return np.array([x0, y0]), np.array([vx, vy])


def _intersect(a: tuple[np.ndarray, np.ndarray], b: tuple[np.ndarray, np.ndarray]) -> np.ndarray | None:
    (p, r), (q, s) = a, b
    cross = r[0] * s[1] - r[1] * s[0]
    if abs(cross) < 1e-9:
        return None
    t = ((q - p)[0] * s[1] - (q - p)[1] * s[0]) / cross
    return p + t * r


def refine_quad(contour: np.ndarray, quad: np.ndarray) -> np.ndarray:
    """Fit a line to the contour points along each side and intersect them.

    Rounded card corners pull a polygon approximation inward; fitting the
    straight middle of each edge recovers the true corner positions.
    """
    pts = contour.reshape(-1, 2).astype(np.float64)
    lines = []
    for index in range(4):
        a, b = quad[index].astype(np.float64), quad[(index + 1) % 4].astype(np.float64)
        edge = b - a
        length = np.linalg.norm(edge)
        if length < 1:
            return quad
        direction = edge / length
        normal = np.array([-direction[1], direction[0]])
        rel = pts - a
        along = rel @ direction
        dist = np.abs(rel @ normal)
        keep = (along > 0.15 * length) & (along < 0.85 * length) & (dist < max(4.0, 0.03 * length))
        line = _line_from_points(pts[keep])
        if line is None:
            return quad
        lines.append(line)
    corners = []
    for index in range(4):
        point = _intersect(lines[(index - 1) % 4], lines[index])
        if point is None:
            return quad
        corners.append(point)
    refined = order_quad(np.array(corners))
    drift = np.max(np.linalg.norm(refined - quad, axis=1))
    diag = np.linalg.norm(quad[2] - quad[0])
    return refined if drift < 0.08 * diag else quad


def quad_from_contour(contour: np.ndarray) -> tuple[np.ndarray, float]:
    """Return (quad, rectangularity) for an outer contour."""
    hull = cv2.convexHull(contour)
    perimeter = cv2.arcLength(hull, True)
    quad = None
    for fraction in (0.01, 0.015, 0.02, 0.03, 0.04, 0.05, 0.06):
        approx = cv2.approxPolyDP(hull, fraction * perimeter, True)
        if len(approx) == 4 and cv2.isContourConvex(approx):
            quad = order_quad(approx.reshape(4, 2))
            break
    if quad is None:
        quad = order_quad(cv2.boxPoints(cv2.minAreaRect(hull)))
    quad = refine_quad(contour, quad)
    contour_area = float(cv2.contourArea(contour))
    quad_area = float(abs(cv2.contourArea(quad)))
    rectangularity = contour_area / quad_area if quad_area > 0 else 0.0
    return quad, min(1.0, rectangularity)


def quad_from_mask(mask: np.ndarray) -> tuple[np.ndarray, float] | None:
    contours, _ = cv2.findContours(mask.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    if not contours:
        return None
    contour = max(contours, key=cv2.contourArea)
    if cv2.contourArea(contour) < 100:
        return None
    return quad_from_contour(contour)


def quad_iou(a: np.ndarray, b: np.ndarray) -> float:
    inter, _ = cv2.intersectConvexConvex(a.astype(np.float32), b.astype(np.float32))
    area_a = abs(cv2.contourArea(a.astype(np.float32)))
    area_b = abs(cv2.contourArea(b.astype(np.float32)))
    union = area_a + area_b - inter
    return float(inter / union) if union > 0 else 0.0


def quad_overlap(a: np.ndarray, b: np.ndarray) -> float:
    """Fraction of `a` covered by `b`, or the reverse, whichever is larger."""
    inter, _ = cv2.intersectConvexConvex(a.astype(np.float32), b.astype(np.float32))
    smaller = min(abs(cv2.contourArea(a.astype(np.float32))), abs(cv2.contourArea(b.astype(np.float32))))
    return float(inter / smaller) if smaller > 0 else 0.0


def clamp_quad(quad: np.ndarray, width: int, height: int) -> np.ndarray:
    out = quad.copy()
    out[:, 0] = np.clip(out[:, 0], 0, width - 1)
    out[:, 1] = np.clip(out[:, 1], 0, height - 1)
    return out
