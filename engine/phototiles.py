#!/usr/bin/env python3
"""
PhotoTiles - dynamic trading-card restoration in one script
============================================================

Merges PhotoTiles clean / complete (v2), v3 rotation + centering, v4 front/back
pairing, v4.1 cohesive colour matching, v5 / v5.1 conservative deskew, v6 any-batch
JSON and v7 adaptive per-file overrides into one engine and one CLI.

Pipeline, per side:
  1. LOAD     any format (JPEG/PNG/WebP/BMP/TIFF/GIF/HEIC/HEIF/AVIF), EXIF transposed.
  2. CROP     smart crop: candidates from background, Canny, Otsu and nested multi-channel
              edges; each quad is line-fit refined and scored on card aspect (2.5x3.5 or
              booklet 7x2.5), edge support along its perimeter, rectangularity and size.
              Toploader / slab outer shells lose to the card inside them. Falls back to
              full frame + conservative deskew when nothing scores.
  3. WARP     perspective-correct to the exact card ratio when the quad is a card,
              natural aspect for booklets, bbox crop (no warp) for die-cuts.
  4. ORIENT   OCR text direction at 0 / 90 / 270 / 180 when installed; only rotates with a
              clear margin (no rotation beats a wrong rotation). Per-file override wins.
  5. RESTORE  global grey-world + 1% levels once, then quadtree tiles: clean flat tiles
              are culled, the rest get inpaint (small damage only), NLM / bilateral
              denoise, LAB CLAHE and unsharp, feather-blended. Gentle mode for holo /
              refractor foil, text-preserving L sharpen for backs, optional Reinhard
              match to a clean reference scan.
  6. OUTPUT   exact 1050x1470 / 1470x1050 with a uniform margin (keep-aspect for
              booklets and die-cuts), front|back composite, paginated contact sheets.

Batches: sides are paired front/back first, then packed into batches of at most
--batch-mb input megabytes (default 30). A front and its back never split across
batches or zip parts. Each batch streams one pair at a time and writes
batch_NNN/ plus batch_NNN.zip (extra _partN zips if outputs exceed the cap).

Usage:
  python phototiles.py photos/ -o restored/
  python phototiles.py photos/ -o restored/ --batch-mb 30 --overrides overrides.json
  python phototiles.py front.jpg back.jpg -o restored/ --pairing sequential
  python phototiles.py photos/ -o restored/ --dry-run --json      # plan only, no writes
  python phototiles.py photos/ -o restored/ --no-restore          # smart crop only
  python phototiles.py --selftest
  python phototiles.py --serve --port 8000                        # needs fastapi + uvicorn

Overrides JSON (keys are file names or stems, every field optional):
  {"overrides": {"anna_front.jpg": {"rotate": "CCW", "type": "slab", "gentle": true,
     "crop": [x0, y0, x1, y1],              # 0-1000 box, detection then runs inside it
     "quad": [[x, y], [x, y], [x, y], [x, y]],  # 0-1 normalised corners, skips detection
     "side": "back", "blurry": true, "brightness": 0.05, "contrast": 1.1,
     "keep_aspect": true, "reference": "clean_scan.jpg"}}}
  The v6 layout (bboxes / angles / diecut / keep_aspect / fullframe / gentle) is accepted too.

Agent use: --json prints exactly one JSON document on stdout, progress goes to
stderr. Exit codes: 0 ok, 1 some sides failed, 2 usage error, 4 input not found.
"""

from __future__ import annotations

import argparse
import gc
import io
import json
import math
import os
import re
import struct
import subprocess
import sys
import tempfile
import zipfile
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

import cv2
import numpy as np

VERSION = "8.0"
CARD_RATIO = 3.5 / 2.5
BOOKLET_RATIO = 7.0 / 2.5
FINAL_SHORT, FINAL_LONG = 1050, 1470
DEFAULT_BATCH_MB = 30.0
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".gif", ".heic", ".heif", ".avif"}
ROTATIONS = ("0", "CW", "CCW", "180")
CARD_TYPES = ("rectangular", "slab", "booklet", "diecut", "fullframe")

MAGIC_RESTORED = b"rimg"
MAGIC_INPAINT = b"inpt"
MAGIC_DENOISE = b"dnos"
MAGIC_COMPOSITE = b"cmpt"
RefinementMode = Literal["REPLACE", "ADD"]

EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_NOT_FOUND = 0, 1, 2, 4


def log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


# ============================================================== loading


def load_image_any(source: str | Path | bytes, filename: str | None = None) -> np.ndarray:
    """Decode any supported format to BGR uint8, EXIF-transposed, alpha flattened on white."""
    from PIL import Image, ImageOps

    name = str(filename or (source if not isinstance(source, bytes | bytearray) else "image"))
    data = bytes(source) if isinstance(source, bytes | bytearray) else Path(source).read_bytes()
    if name.lower().endswith((".heic", ".heif", ".avif")):
        try:
            import pillow_heif

            pillow_heif.register_heif_opener()
        except ImportError:
            pass
    try:
        image = Image.open(io.BytesIO(data))
        image.load()
    except Exception:
        return _load_with_ffmpeg(data, name)
    image = ImageOps.exif_transpose(image)
    if image.mode in ("RGBA", "LA", "P", "PA"):
        image = image.convert("RGBA")
        canvas = Image.new("RGBA", image.size, (255, 255, 255, 255))
        image = Image.alpha_composite(canvas, image)
    rgb = np.asarray(image.convert("RGB"))
    return np.ascontiguousarray(rgb[:, :, ::-1])


def _load_with_ffmpeg(data: bytes, name: str) -> np.ndarray:
    suffix = Path(name).suffix or ".img"
    with tempfile.TemporaryDirectory() as tmp:
        src, dst = Path(tmp) / f"in{suffix}", Path(tmp) / "out.png"
        src.write_bytes(data)
        result = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), str(dst)], capture_output=True, text=True)
        image = cv2.imread(str(dst), cv2.IMREAD_COLOR) if result.returncode == 0 else None
    if image is None:
        raise ValueError(f"cannot decode {name}")
    return image


def save_image(path: Path, image: np.ndarray, fmt: str = "png") -> Path:
    path = path.with_suffix(f".{fmt}")
    path.parent.mkdir(parents=True, exist_ok=True)
    params = {"jpg": [cv2.IMWRITE_JPEG_QUALITY, 95], "webp": [cv2.IMWRITE_WEBP_QUALITY, 95], "png": [cv2.IMWRITE_PNG_COMPRESSION, 6]}[fmt]
    if not cv2.imwrite(str(path), image, params):
        raise OSError(f"could not write {path}")
    return path


# ============================================================== tile format (3D Tiles style)


@dataclass
class BoundingBox2D:
    x0: int
    y0: int
    x1: int
    y1: int

    @property
    def width(self) -> int:
        return self.x1 - self.x0

    @property
    def height(self) -> int:
        return self.y1 - self.y0

    def to_list(self) -> list[int]:
        return [self.x0, self.y0, self.x1, self.y1]


@dataclass
class TileNode:
    tile_id: str
    bounds: BoundingBox2D
    level: int
    geometric_error: float
    refine: RefinementMode
    magic: bytes | None = None
    damage_score: float = 0.0
    noise_sigma: float = 0.0
    children: list[TileNode] = field(default_factory=list)

    def to_manifest_dict(self) -> dict[str, Any]:
        node: dict[str, Any] = {
            "id": self.tile_id,
            "boundingVolume": {"box2d": self.bounds.to_list()},
            "geometricError": round(self.geometric_error, 4),
            "refine": self.refine,
            "metadata": {"level": self.level, "damageScore": round(self.damage_score, 4), "noiseSigma": round(self.noise_sigma, 4)},
        }
        if self.magic is not None:
            node["content"] = {"uri": f"tiles/{self.tile_id}.{self.magic.decode('ascii')}"}
        if self.children:
            node["children"] = [child.to_manifest_dict() for child in self.children]
        return node


def pack_tile_binary(magic: bytes, feature_table: dict, batch_table: dict, payload: bytes) -> bytes:
    """Serialise a tile with the 3D Tiles 1.0 28-byte header layout."""
    if len(magic) != 4:
        raise ValueError("magic must be exactly 4 bytes")

    def pad8(data: bytes) -> bytes:
        rem = len(data) % 8
        return data + (b" " * (8 - rem) if rem else b"")

    ft = pad8(json.dumps(feature_table, separators=(",", ":")).encode())
    bt = pad8(json.dumps(batch_table, separators=(",", ":")).encode())
    total = 28 + len(ft) + len(bt) + len(payload)
    return struct.pack("<4sIIIIII", magic, 1, total, len(ft), 0, len(bt), 0) + ft + bt + payload


def unpack_tile_binary(blob: bytes) -> tuple[bytes, dict, dict, bytes]:
    magic, version, total, ft_len, ft_bin, bt_len, bt_bin = struct.unpack("<4sIIIIII", blob[:28])
    if version != 1 or len(blob) != total:
        raise ValueError("invalid or truncated tile binary")
    offset = 28
    ft = json.loads(blob[offset : offset + ft_len].decode())
    offset += ft_len + ft_bin
    bt = json.loads(blob[offset : offset + bt_len].decode())
    offset += bt_len + bt_bin
    return magic, ft, bt, blob[offset:]


# ============================================================== metrics


def estimate_noise_sigma(gray: np.ndarray) -> float:
    """Robust MAD noise estimate (Immerkaer kernel)."""
    if gray.shape[0] < 4 or gray.shape[1] < 4:
        return 0.0
    kernel = np.array([[1, -2, 1], [-2, 4, -2], [1, -2, 1]], dtype=np.float32)
    conv = cv2.filter2D(gray.astype(np.float32), -1, kernel)
    return float(np.median(np.abs(conv)) * 1.4826 / 6.0)


def superpixel_graph(image: np.ndarray, n_segments: int = 200) -> dict[str, Any]:
    """Region graph for consistency metrics: SLIC when scikit-image is installed, else a grid."""
    h, w = image.shape[:2]
    rgb = image[:, :, ::-1].astype(np.float32) / 255.0
    seg = None
    try:
        from skimage.segmentation import slic

        seg = slic(rgb, n_segments=n_segments, compactness=10.0, start_label=0, channel_axis=-1)
    except Exception:
        gh = max(1, int(round(math.sqrt(n_segments * h / max(1, w)))))
        gw = max(1, int(round(math.sqrt(n_segments * w / max(1, h)))))
        yy, xx = np.mgrid[0:h, 0:w]
        seg = np.minimum(yy * gh // h, gh - 1) * gw + np.minimum(xx * gw // w, gw - 1)
    seg = seg.astype(np.int64)
    n = int(seg.max()) + 1
    flat = seg.reshape(-1)
    counts = np.bincount(flat, minlength=n).astype(np.float32)
    feats = np.stack([np.bincount(flat, weights=rgb[:, :, c].reshape(-1), minlength=n) for c in range(3)], axis=1) / np.maximum(
        counts[:, None], 1
    )
    pairs = np.concatenate([np.stack([seg[:, :-1].ravel(), seg[:, 1:].ravel()], 1), np.stack([seg[:-1].ravel(), seg[1:].ravel()], 1)])
    pairs = pairs[pairs[:, 0] != pairs[:, 1]]
    pairs = np.unique(np.sort(pairs, axis=1), axis=0) if len(pairs) else np.zeros((0, 2), np.int64)
    dist = np.linalg.norm(feats[pairs[:, 0]] - feats[pairs[:, 1]], axis=1) if len(pairs) else np.zeros(0)
    return {"seg": seg, "n_nodes": n, "node_feats": feats, "edge_index": pairs.T, "edge_weight": np.exp(-dist * dist / 0.05)}


def graph_edge_energy(node_feats: np.ndarray, graph: dict[str, Any]) -> float:
    """0.5 * sum w_ij ||x_i - x_j||^2 per edge: always >= 0 (never x^T L x with a flipped L)."""
    ei, weights = graph["edge_index"], graph["edge_weight"]
    if ei.shape[1] == 0:
        return 0.0
    diff = node_feats[ei[0]] - node_feats[ei[1]]
    return float(0.5 * np.sum(weights * np.sum(diff * diff, axis=1)) / ei.shape[1])


def fiedler_vector(graph: dict[str, Any]) -> tuple[np.ndarray, np.ndarray]:
    """Second-smallest eigenvector of L = D - W (spectral use only)."""
    n, ei, weights = graph["n_nodes"], graph["edge_index"], graph["edge_weight"]
    lap = np.zeros((n, n))
    np.add.at(lap, (ei[0], ei[0]), weights)
    np.add.at(lap, (ei[1], ei[1]), weights)
    np.add.at(lap, (ei[0], ei[1]), -weights)
    np.add.at(lap, (ei[1], ei[0]), -weights)
    vals, vecs = np.linalg.eigh(lap)
    return vals[:8], vecs[:, 1] if n > 1 else vecs[:, 0]


def image_metrics(bgr: np.ndarray, graph: bool = True) -> dict[str, Any]:
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    out: dict[str, Any] = {
        "sharpness_lap_var": round(float(cv2.Laplacian(gray, cv2.CV_32F).var()), 1),
        "contrast_std": round(float(gray.std()), 1),
        "brightness_mean": round(float(gray.mean()), 1),
        "noise_sigma": round(estimate_noise_sigma(gray), 2),
        "size": [int(bgr.shape[1]), int(bgr.shape[0])],
    }
    if graph:
        small = _fit_long(bgr, 512)
        g = superpixel_graph(small)
        out["graph_energy"] = round(graph_edge_energy(g["node_feats"], g), 6)
    return out


def detect_holo(bgr: np.ndarray) -> bool:
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    sparkle = float(np.percentile(np.abs(cv2.Laplacian(cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY), cv2.CV_32F)), 99))
    return float(hsv[:, :, 1].std()) > 55 and sparkle > 35


def detect_damage_mask(bgr: np.ndarray, max_blob_fraction: float = 0.0015) -> np.ndarray:
    """Thin scratch / dust mask. Large bright blobs (sleeve glare) are dropped: inpainting them hallucinates."""
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    _, mask = cv2.threshold(cv2.absdiff(gray, cv2.medianBlur(gray, 5)), 28, 255, cv2.THRESH_BINARY)
    mask = cv2.dilate(mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)), iterations=1)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    limit = max_blob_fraction * mask.size
    for index in range(1, count):
        if stats[index, cv2.CC_STAT_AREA] > limit:
            mask[labels == index] = 0
    return mask


# ============================================================== global colour


def white_balance_grayworld(bgr: np.ndarray, clip: float = 0.15) -> np.ndarray:
    """One global pass (not per tile) with clipped gains so foil never shifts tile to tile."""
    img = bgr.astype(np.float32)
    means = img.reshape(-1, 3).mean(axis=0)
    gains = np.clip(means.mean() / np.maximum(means, 1e-6), 1 - clip, 1 + clip)
    return np.clip(img * gains[None, None, :], 0, 255).astype(np.uint8)


def auto_levels(bgr: np.ndarray, clip_pct: float = 1.0) -> np.ndarray:
    out = bgr.copy()
    for c in range(3):
        lo, hi = np.percentile(bgr[:, :, c], [clip_pct, 100 - clip_pct])
        if hi > lo:
            out[:, :, c] = np.clip((bgr[:, :, c].astype(np.float32) - lo) * 255.0 / (hi - lo), 0, 255).astype(np.uint8)
    return out


def lab_stats(bgr: np.ndarray) -> list[tuple[float, float]]:
    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    return [(float(lab[:, :, i].mean()), float(lab[:, :, i].std() + 1e-6)) for i in range(3)]


def reinhard_match(
    bgr: np.ndarray, ref: Sequence[tuple[float, float]], blend: float = 0.65, channels: Sequence[int] = (0, 1, 2)
) -> np.ndarray:
    """Cohesive colour transfer toward a clean reference scan (std ratio clipped 0.7-1.4)."""
    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    out = lab.copy()
    for ch in channels:
        mean, std = float(lab[:, :, ch].mean()), float(lab[:, :, ch].std() + 1e-6)
        ref_mean, ref_std = ref[ch]
        matched = (lab[:, :, ch] - mean) * np.clip(ref_std / std, 0.7, 1.4) + ref_mean
        out[:, :, ch] = lab[:, :, ch] * (1 - blend) + matched * blend
    return cv2.cvtColor(np.clip(out, 0, 255).astype(np.uint8), cv2.COLOR_LAB2BGR)


def _unsharp(img: np.ndarray, sigma: float, amount: float) -> np.ndarray:
    return cv2.addWeighted(img, 1 + amount, cv2.GaussianBlur(img, (0, 0), sigmaX=sigma), -amount, 0)


def _fit_long(img: np.ndarray, long_side: int) -> np.ndarray:
    h, w = img.shape[:2]
    scale = long_side / max(h, w)
    if scale >= 1:
        return img
    return cv2.resize(img, (max(1, round(w * scale)), max(1, round(h * scale))), interpolation=cv2.INTER_AREA)


# ============================================================== smart crop


def order_quad(points: np.ndarray) -> np.ndarray:
    """Corners as top-left, top-right, bottom-right, bottom-left."""
    pts = np.asarray(points, dtype=np.float64).reshape(4, 2)
    center = pts.mean(axis=0)
    pts = pts[np.argsort(np.arctan2(pts[:, 1] - center[1], pts[:, 0] - center[0]))]
    return np.roll(pts, -int(np.argmin(pts.sum(axis=1))), axis=0).astype(np.float32)


def quad_sides(quad: np.ndarray) -> tuple[float, float, float, float]:
    tl, tr, br, bl = quad
    return (float(np.linalg.norm(tr - tl)), float(np.linalg.norm(br - tr)), float(np.linalg.norm(br - bl)), float(np.linalg.norm(bl - tl)))


def quad_shape(quad: np.ndarray) -> tuple[float, float, float, float]:
    """(width, height, long/short ratio, keystone)."""
    top, right, bottom, left = quad_sides(quad)
    width, height = (top + bottom) / 2, (left + right) / 2
    ratio = max(width, height) / max(1e-6, min(width, height))
    keystone = max(max(top, bottom) / max(1e-6, min(top, bottom)), max(left, right) / max(1e-6, min(left, right)))
    return width, height, ratio, keystone


def aspect_fit(ratio: float) -> tuple[float, str]:
    card = math.exp(-(((ratio - CARD_RATIO) / 0.12) ** 2))
    booklet = math.exp(-(((ratio - BOOKLET_RATIO) / 0.28) ** 2))
    return (card, "card") if card >= booklet else (booklet, "booklet")


def _fit_line(points: np.ndarray) -> tuple[np.ndarray, np.ndarray] | None:
    if len(points) < 2:
        return None
    vx, vy, x0, y0 = cv2.fitLine(points.astype(np.float32), cv2.DIST_HUBER, 0, 0.01, 0.01).flatten()
    return np.array([x0, y0]), np.array([vx, vy])


def _intersect(a: tuple[np.ndarray, np.ndarray], b: tuple[np.ndarray, np.ndarray]) -> np.ndarray | None:
    (p, r), (q, s) = a, b
    cross = r[0] * s[1] - r[1] * s[0]
    if abs(cross) < 1e-9:
        return None
    return p + (((q - p)[0] * s[1] - (q - p)[1] * s[0]) / cross) * r


def refine_quad(contour: np.ndarray, quad: np.ndarray) -> np.ndarray:
    """Fit a line to the straight middle of each side and intersect: rounded corners stop pulling corners inward."""
    pts = contour.reshape(-1, 2).astype(np.float64)
    lines = []
    for index in range(4):
        a, b = quad[index].astype(np.float64), quad[(index + 1) % 4].astype(np.float64)
        length = float(np.linalg.norm(b - a))
        if length < 1:
            return quad
        direction = (b - a) / length
        normal = np.array([-direction[1], direction[0]])
        rel = pts - a
        along, dist = rel @ direction, np.abs(rel @ normal)
        line = _fit_line(pts[(along > 0.15 * length) & (along < 0.85 * length) & (dist < max(4.0, 0.03 * length))])
        if line is None:
            return quad
        lines.append(line)
    corners = [_intersect(lines[(i - 1) % 4], lines[i]) for i in range(4)]
    if any(c is None for c in corners):
        return quad
    refined = order_quad(np.array(corners))
    drift = float(np.max(np.linalg.norm(refined - quad, axis=1)))
    return refined if drift < 0.08 * float(np.linalg.norm(quad[2] - quad[0])) else quad


def quad_from_contour(contour: np.ndarray) -> tuple[np.ndarray, float]:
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
    quad_area = float(abs(cv2.contourArea(quad)))
    return quad, min(1.0, float(cv2.contourArea(contour)) / quad_area) if quad_area > 0 else 0.0


def _background_mask(image: np.ndarray) -> np.ndarray:
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB).astype(np.float32)
    band = max(4, min(lab.shape[:2]) // 40)
    border = np.concatenate(
        [lab[:band].reshape(-1, 3), lab[-band:].reshape(-1, 3), lab[:, :band].reshape(-1, 3), lab[:, -band:].reshape(-1, 3)]
    )
    background = np.median(border, axis=0)
    spread = np.percentile(np.linalg.norm(border - background, axis=1), 90)
    mask = (np.linalg.norm(lab - background, axis=2) > max(18.0, spread * 1.8)).astype(np.uint8) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))
    return cv2.morphologyEx(mask, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15)))


def _filled_edge_mask(gray: np.ndarray) -> np.ndarray:
    blurred = cv2.GaussianBlur(gray, (5, 5), 0)
    median = float(np.median(blurred))
    edges = cv2.Canny(blurred, int(max(10, 0.66 * median)), int(min(255, 1.33 * median + 30)))
    edges = cv2.dilate(edges, np.ones((3, 3), np.uint8), iterations=2)
    edges = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    contours, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    cv2.drawContours(edges, contours, -1, 255, thickness=cv2.FILLED)
    return edges


def _otsu_mask(gray: np.ndarray) -> np.ndarray:
    _, otsu = cv2.threshold(cv2.GaussianBlur(gray, (7, 7), 0), 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    if np.mean(np.concatenate([otsu[0], otsu[-1], otsu[:, 0], otsu[:, -1]])) > 127:
        otsu = 255 - otsu
    return cv2.morphologyEx(otsu, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (11, 11)))


def _multi_edges(image: np.ndarray) -> np.ndarray:
    """Thin edges from lightness, saturation and both chroma axes; contours are read nested (RETR_LIST)."""
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    combined = np.zeros(image.shape[:2], np.uint8)
    for channel in (lab[:, :, 0], hsv[:, :, 1], lab[:, :, 1], lab[:, :, 2]):
        blurred = cv2.bilateralFilter(channel, 7, 40, 7)
        median = float(np.median(blurred))
        combined |= cv2.Canny(blurred, int(max(8, 0.5 * median)), int(min(255, max(40, 1.2 * median))))
    return cv2.morphologyEx(combined, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))


def _edge_map(gray: np.ndarray) -> np.ndarray:
    blurred = cv2.GaussianBlur(gray, (3, 3), 0)
    median = float(np.median(blurred))
    edges = cv2.Canny(blurred, int(max(10, 0.4 * median)), int(min(255, max(40, 1.0 * median))))
    return cv2.dilate(edges, np.ones((5, 5), np.uint8), iterations=1)


def edge_support(quad: np.ndarray, edges: np.ndarray, samples: int = 240) -> float:
    """Fraction of the quad perimeter (corners excluded) that lies on an image edge."""
    h, w = edges.shape[:2]
    hits = total = 0
    for index in range(4):
        a, b = quad[index], quad[(index + 1) % 4]
        for t in np.linspace(0.08, 0.92, samples // 4):
            x, y = int(round(a[0] + (b[0] - a[0]) * t)), int(round(a[1] + (b[1] - a[1]) * t))
            if 0 <= x < w and 0 <= y < h:
                total += 1
                hits += edges[y, x] > 0
    return hits / total if total else 0.0


@dataclass
class CropCandidate:
    quad: np.ndarray
    score: float
    kind: str
    method: str
    detail: dict[str, float]


DEFAULT_MODEL = Path(__file__).resolve().parent / "models" / "card-seg.onnx"


class CardSegmenter:
    """Ultralytics YOLO-seg ONNX export (output0 [1, 4+nc+32, N], output1 [1, 32, mh, mw])."""

    def __init__(self, model_path: Path, conf: float = 0.35, iou: float = 0.5):
        import onnxruntime as ort

        self.session = ort.InferenceSession(str(model_path), providers=["CPUExecutionProvider"])
        shape = self.session.get_inputs()[0].shape
        self.size = int(shape[2]) if isinstance(shape[2], int) else 640
        self.input_name = self.session.get_inputs()[0].name
        self.conf, self.iou = conf, iou

    def masks(self, image: np.ndarray) -> list[tuple[np.ndarray, float]]:
        """(binary mask at image resolution, confidence) per detected card."""
        h, w = image.shape[:2]
        scale = min(self.size / h, self.size / w)
        nh, nw = round(h * scale), round(w * scale)
        top, left = (self.size - nh) // 2, (self.size - nw) // 2
        canvas = np.full((self.size, self.size, 3), 114, np.uint8)
        canvas[top : top + nh, left : left + nw] = cv2.resize(image, (nw, nh), interpolation=cv2.INTER_LINEAR)
        blob = cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB).astype(np.float32).transpose(2, 0, 1)[None] / 255.0
        preds, protos = self.session.run(None, {self.input_name: blob})
        preds, protos = preds[0].T, protos[0]
        nc = preds.shape[1] - 4 - protos.shape[0]
        scores = preds[:, 4 : 4 + nc].max(axis=1)
        keep = scores >= self.conf
        if not np.any(keep):
            return []
        preds, scores = preds[keep], scores[keep]
        boxes = np.stack([preds[:, 0] - preds[:, 2] / 2, preds[:, 1] - preds[:, 3] / 2, preds[:, 2], preds[:, 3]], axis=1)
        indices = np.array(cv2.dnn.NMSBoxes(boxes.tolist(), scores.tolist(), self.conf, self.iou)).reshape(-1)
        mh, mw = protos.shape[1:]
        flat = protos.reshape(protos.shape[0], -1)
        out = []
        for index in indices:
            mask = (1 / (1 + np.exp(-(preds[index, 4 + nc :] @ flat)))).reshape(mh, mw)
            x0, y0, bw, bh = boxes[index]
            sx, sy = mw / self.size, mh / self.size
            cropped = np.zeros_like(mask)
            cx0, cy0 = int(max(0, np.floor(x0 * sx))), int(max(0, np.floor(y0 * sy)))
            cx1, cy1 = int(min(mw, np.ceil((x0 + bw) * sx))), int(min(mh, np.ceil((y0 + bh) * sy)))
            cropped[cy0:cy1, cx0:cx1] = mask[cy0:cy1, cx0:cx1]
            full = cv2.resize(cropped, (self.size, self.size), interpolation=cv2.INTER_LINEAR)[top : top + nh, left : left + nw]
            out.append(((cv2.resize(full, (w, h), interpolation=cv2.INTER_LINEAR) > 0.5).astype(np.uint8) * 255, float(scores[index])))
        return out


_segmenter: CardSegmenter | None = None
_segmenter_path: Path | None = DEFAULT_MODEL


def set_model(path: Path | None) -> None:
    """Select the YOLO-seg model (None disables it; OpenCV candidates are used alone)."""
    global _segmenter, _segmenter_path
    _segmenter, _segmenter_path = None, path


def get_segmenter() -> CardSegmenter | None:
    global _segmenter, _segmenter_path
    if _segmenter is None and _segmenter_path is not None:
        try:
            if _segmenter_path.is_file():
                _segmenter = CardSegmenter(_segmenter_path)
        except Exception as exc:
            log(f"card-seg model unavailable ({exc}); using OpenCV candidates only")
        if _segmenter is None:
            _segmenter_path = None
    return _segmenter


@dataclass
class _Line:
    angle: float  # tan of the deviation from horizontal (H) or vertical (V)
    offset: float  # y at x = w/2 (H) or x at y = h/2 (V)
    intervals: list[tuple[float, float]]  # covered spans along the line axis

    @property
    def covered(self) -> float:
        return sum(b - a for a, b in self.intervals)


def _segments(gray: np.ndarray) -> np.ndarray:
    try:
        found = cv2.createLineSegmentDetector(cv2.LSD_REFINE_STD).detect(cv2.GaussianBlur(gray, (3, 3), 0))[0]
        if found is not None:
            return found.reshape(-1, 4)
    except cv2.error:
        pass
    edges = cv2.Canny(cv2.GaussianBlur(gray, (5, 5), 0), 40, 120)
    found = cv2.HoughLinesP(edges, 1, np.pi / 360, 40, minLineLength=int(0.04 * max(gray.shape)), maxLineGap=6)
    return found.reshape(-1, 4).astype(np.float32) if found is not None else np.zeros((0, 4), np.float32)


def _union_length(intervals: list[tuple[float, float]], lo: float, hi: float) -> float:
    clipped = sorted((max(a, lo), min(b, hi)) for a, b in intervals if b > lo and a < hi)
    total, cursor = 0.0, lo
    for a, b in clipped:
        if b > cursor:
            total += b - max(a, cursor)
            cursor = b
    return total


def _merged_lines(segments: np.ndarray, w: int, h: int, vertical: bool) -> list[_Line]:
    x1, y1, x2, y2 = segments.T
    if vertical:
        x1, y1, x2, y2 = y1, x1, y2, x2
        w, h = h, w
    dx, dy = x2 - x1, y2 - y1
    length = np.hypot(dx, dy)
    keep = (length >= 0.025 * w) & (np.abs(dy) <= np.abs(dx) * math.tan(math.radians(22)))
    lines: list[_Line] = []
    order = np.argsort(-length[keep])
    sx1, sy1, sx2, sy2, sdx, sdy = (a[keep][order] for a in (x1, y1, x2, y2, dx, dy))
    tol = max(3.0, 0.006 * h)
    for a1, b1, a2, b2, ddx, ddy in zip(sx1, sy1, sx2, sy2, sdx, sdy, strict=True):
        slope = float(ddy / ddx) if ddx else 0.0
        mid_x, mid_y = (a1 + a2) / 2, (b1 + b2) / 2
        offset = float(mid_y + slope * (w / 2 - mid_x))
        span = (float(min(a1, a2)), float(max(a1, a2)))
        for line in lines:
            if abs(line.angle - slope) < 0.05 and abs(line.offset - offset) < tol:
                line.intervals.append(span)
                break
        else:
            lines.append(_Line(slope, offset, [span]))
    lines = [line for line in lines if line.covered >= 0.06 * w]
    lines.sort(key=lambda line: line.covered, reverse=True)
    return lines[:36]


def _intersect_hv(hl: _Line, vl: _Line, w: int, h: int) -> tuple[float, float]:
    th, oh, tv, ov = hl.angle, hl.offset, vl.angle, vl.offset
    x = (ov + tv * (oh - h / 2 - th * w / 2)) / (1 - tv * th)
    return x, oh + th * (x - w / 2)


def line_candidates(gray: np.ndarray) -> list[tuple[np.ndarray, float, dict[str, float]]]:
    """Rectangles assembled from pairs of long near-horizontal and near-vertical segments.

    Returns (quad, side coverage, detail): coverage is the mean fraction of each side that
    is backed by a straight segment, so stand clips or fingers only cost the hidden part."""
    h, w = gray.shape[:2]
    segments = _segments(gray)
    if len(segments) == 0:
        return []
    horizontal, vertical = _merged_lines(segments, w, h, False), _merged_lines(segments, w, h, True)
    if len(horizontal) < 2 or len(vertical) < 2:
        return []
    hp = [(i, j) for i in range(len(horizontal)) for j in range(len(horizontal)) if horizontal[j].offset - horizontal[i].offset > 0.08 * h]
    vp = [(i, j) for i in range(len(vertical)) for j in range(len(vertical)) if vertical[j].offset - vertical[i].offset > 0.08 * w]
    if not hp or not vp:
        return []
    heights = np.array([horizontal[j].offset - horizontal[i].offset for i, j in hp])
    widths = np.array([vertical[j].offset - vertical[i].offset for i, j in vp])
    hcov = np.array([horizontal[i].covered + horizontal[j].covered for i, j in hp])
    vcov = np.array([vertical[i].covered + vertical[j].covered for i, j in vp])
    W, H = np.meshgrid(widths, heights)
    ratio = np.maximum(W, H) / np.maximum(1e-6, np.minimum(W, H))
    fit = np.maximum(np.exp(-(((ratio - CARD_RATIO) / 0.12) ** 2)), np.exp(-(((ratio - BOOKLET_RATIO) / 0.28) ** 2)))
    fraction = W * H / (w * h)
    prior = fit * (np.minimum(1, hcov[:, None] / (2 * W)) + np.minimum(1, vcov[None, :] / (2 * H)))
    prior[(fit < 0.45) | (fraction < 0.04) | (fraction > 0.98)] = -1
    top = np.argsort(prior, axis=None)[::-1][:400]
    out = []
    for flat in top:
        r, c = divmod(int(flat), len(vp))
        if prior[r, c] <= 0:
            break
        t, b = horizontal[hp[r][0]], horizontal[hp[r][1]]
        lft, rgt = vertical[vp[c][0]], vertical[vp[c][1]]
        corners = [_intersect_hv(t, lft, w, h), _intersect_hv(t, rgt, w, h), _intersect_hv(b, rgt, w, h), _intersect_hv(b, lft, w, h)]
        quad = np.array(corners, np.float32)
        if not cv2.isContourConvex(quad.reshape(-1, 1, 2)) or quad_shape(quad)[3] > 1.45:
            continue
        (x0, y0), (x1, y1), (x2, y2), (x3, y3) = corners
        sides = [
            _union_length(t.intervals, min(x0, x1), max(x0, x1)) / max(1e-6, abs(x1 - x0)),
            _union_length(b.intervals, min(x3, x2), max(x3, x2)) / max(1e-6, abs(x2 - x3)),
            _union_length(lft.intervals, min(y0, y3), max(y0, y3)) / max(1e-6, abs(y3 - y0)),
            _union_length(rgt.intervals, min(y1, y2), max(y1, y2)) / max(1e-6, abs(y2 - y1)),
        ]
        coverage = 0.6 * float(np.mean(sides)) + 0.4 * float(np.min(sides))
        parallel = math.exp(-(((abs(t.angle - b.angle) + abs(lft.angle - rgt.angle)) / 0.08) ** 2))
        out.append((quad, coverage, {"side_coverage": [round(s, 2) for s in sides], "parallel": round(parallel, 3)}))
    return out


def _border_touches(quad: np.ndarray, w: int, h: int, tol: float = 0.006) -> int:
    xs, ys = quad[:, 0], quad[:, 1]
    tx, ty = tol * w, tol * h
    return int(xs.min() <= tx) + int(xs.max() >= w - 1 - tx) + int(ys.min() <= ty) + int(ys.max() >= h - 1 - ty)


def card_candidates(image: np.ndarray, work_side: int = 1024) -> tuple[list[CropCandidate], float]:
    """Score every rectangular contour in the photo as a possible card. Returns (candidates, scale)."""
    h, w = image.shape[:2]
    scale = min(1.0, work_side / max(h, w))
    small = cv2.resize(image, (round(w * scale), round(h * scale)), interpolation=cv2.INTER_AREA) if scale < 1 else image
    sh, sw = small.shape[:2]
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    edges = _edge_map(gray)
    area = float(sh * sw)
    raw: list[tuple[np.ndarray, float, str]] = []
    for name, mask, nested in (
        ("background", _background_mask(small), False),
        ("edges", _filled_edge_mask(gray), False),
        ("otsu", _otsu_mask(gray), False),
        ("nested-edges", _multi_edges(small), True),
    ):
        contours, _ = cv2.findContours(mask, cv2.RETR_LIST if nested else cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        for contour in contours:
            fraction = cv2.contourArea(contour) / area
            if 0.04 <= fraction <= 0.995:
                quad, rectangularity = quad_from_contour(contour)
                raw.append((quad, rectangularity, name))
    candidates: list[CropCandidate] = []
    segmenter = get_segmenter()
    if segmenter is not None:
        for mask, confidence in segmenter.masks(small):
            contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
            if not contours:
                continue
            contour = max(contours, key=cv2.contourArea)
            if cv2.contourArea(contour) < 0.01 * area:
                continue
            quad, rectangularity = quad_from_contour(contour)
            ratio = quad_shape(quad)[2]
            aspect, kind = aspect_fit(ratio)
            support = edge_support(quad, edges)
            fraction = abs(cv2.contourArea(quad)) / area
            score = 0.4 * confidence + 0.2 * aspect + 0.2 * support + 0.2 * rectangularity
            candidates.append(
                CropCandidate(
                    quad,
                    float(score),
                    kind,
                    "yolo-seg",
                    {
                        "confidence": round(confidence, 3),
                        "aspect": round(aspect, 3),
                        "edge_support": round(support, 3),
                        "rectangularity": round(rectangularity, 3),
                        "area_fraction": round(fraction, 3),
                        "ratio": round(ratio, 3),
                    },
                )
            )
    for quad, coverage, extra in line_candidates(gray):
        ratio = quad_shape(quad)[2]
        aspect, kind = aspect_fit(ratio)
        fraction = abs(cv2.contourArea(quad)) / area
        support = edge_support(quad, edges)
        score = 0.28 * aspect + 0.42 * coverage + 0.15 * min(1.0, math.sqrt(fraction / 0.35)) + 0.15 * extra["parallel"]
        score *= 0.93 ** _border_touches(quad, sw, sh) * (0.85 if extra["parallel"] < 0.4 else 1.0)
        detail = {
            "aspect": round(aspect, 3),
            "coverage": round(coverage, 3),
            "edge_support": round(support, 3),
            "area_fraction": round(fraction, 3),
            "ratio": round(ratio, 3),
        }
        candidates.append(CropCandidate(order_quad(quad), float(score), kind, "lines", {**detail, **extra}))
    for quad, rectangularity, name in raw:
        _, _, ratio, keystone = quad_shape(quad)
        if keystone > 1.6 or ratio > 3.4:
            continue
        fraction = abs(cv2.contourArea(quad)) / area
        aspect, kind = aspect_fit(ratio)
        support = edge_support(quad, edges)
        score = 0.32 * aspect + 0.30 * support + 0.18 * rectangularity + 0.20 * min(1.0, math.sqrt(fraction / 0.35))
        score *= 0.93 ** _border_touches(quad, sw, sh)
        candidates.append(
            CropCandidate(
                quad,
                float(score),
                kind,
                name,
                {
                    "aspect": round(aspect, 3),
                    "edge_support": round(support, 3),
                    "rectangularity": round(rectangularity, 3),
                    "area_fraction": round(fraction, 3),
                    "ratio": round(ratio, 3),
                },
            )
        )
    candidates = [c for c in candidates if c.method == "yolo-seg" or c.detail["area_fraction"] >= 0.08]
    candidates.sort(key=lambda c: c.score, reverse=True)
    geometric = [c for c in candidates if c.method != "yolo-seg"]
    for i, cand in enumerate(candidates):
        if cand.method != "yolo-seg":
            continue
        snap = max(geometric, key=lambda g: _iou(g.quad, cand.quad), default=None)
        if snap is not None and _iou(snap.quad, cand.quad) >= 0.9:
            candidates[i] = replace(
                cand, quad=snap.quad, method=f"yolo-seg+{snap.method}", detail={**cand.detail, "ratio": snap.detail["ratio"]}
            )
    return merge_booklet_panels(candidates), scale


def _iou(a: np.ndarray, b: np.ndarray) -> float:
    inter, _ = cv2.intersectConvexConvex(a.astype(np.float32), b.astype(np.float32))
    union = abs(cv2.contourArea(a)) + abs(cv2.contourArea(b)) - inter
    return float(inter / union) if union > 0 else 0.0


def detect_card(image: np.ndarray, prefer_inner: bool = False) -> tuple[CropCandidate | None, list[CropCandidate], float]:
    """Pick the card quad (in work-resolution coordinates). Returns (chosen, candidates, scale)."""
    candidates, scale = card_candidates(image)
    chosen = choose_card(candidates, prefer_inner=prefer_inner)
    if chosen is not None and not prefer_inner:
        small = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else image
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        chosen = expand_to_card_edge(chosen, candidates, cv2.Canny(cv2.GaussianBlur(gray, (3, 3), 0), 50, 150))
    return chosen, candidates, scale


def _contains(outer: np.ndarray, inner: np.ndarray) -> float:
    inter, _ = cv2.intersectConvexConvex(outer.astype(np.float32), inner.astype(np.float32))
    inner_area = abs(cv2.contourArea(inner.astype(np.float32)))
    return float(inter / inner_area) if inner_area > 0 else 0.0


def _band_density(edges: np.ndarray, outer: np.ndarray, inner: np.ndarray) -> tuple[float, float]:
    """Edge density of the ring between two nested quads, and of the inner quad itself."""
    ring = np.zeros(edges.shape[:2], np.uint8)
    cv2.fillPoly(ring, [outer.astype(np.int32)], 255)
    cv2.fillPoly(ring, [inner.astype(np.int32)], 0)
    core = np.zeros_like(ring)
    cv2.fillPoly(core, [inner.astype(np.int32)], 255)
    if not ring.any() or not core.any():
        return 0.0, 1.0
    return float(edges[ring > 0].mean() / 255), float(edges[core > 0].mean() / 255)


def expand_to_card_edge(best: CropCandidate, candidates: list[CropCandidate], edges: np.ndarray) -> CropCandidate:
    """Grow from an inner art frame to the physical card edge.

    A slightly larger card-shaped candidate that contains `best` wins when the ring between
    them is busier than the inside (printed border, nameplate). A smooth ring is toploader
    plastic or background, so growth stops there."""
    for _ in range(3):
        area = abs(cv2.contourArea(best.quad))
        grown = None
        for other in candidates[:16]:
            other_area = abs(cv2.contourArea(other.quad))
            if not 1.04 * area < other_area <= 1.45 * area or other.kind != best.kind:
                continue
            if other.detail["aspect"] < 0.9 or other.score < best.score - 0.04 or _contains(other.quad, best.quad) < 0.97:
                continue
            ring, core = _band_density(edges, other.quad, best.quad)
            if ring >= 1.15 * core and (grown is None or other.score > grown.score):
                grown = other
        if grown is None:
            break
        best = replace(grown, detail={**grown.detail, "grown_from": best.method})
    return best


def merge_booklet_panels(candidates: list[CropCandidate]) -> list[CropCandidate]:
    """Two adjoining card-ratio panels of equal height form one open booklet."""
    panels = [c for c in candidates[:12] if c.kind == "card" and c.score >= 0.6]
    merged: list[CropCandidate] = []
    for i, a in enumerate(panels):
        for b in panels[i + 1 :]:
            left, right = (a, b) if a.quad[:, 0].mean() < b.quad[:, 0].mean() else (b, a)
            lw, lh, _, _ = quad_shape(left.quad)
            rw, rh, _, _ = quad_shape(right.quad)
            if min(lw, rw) <= min(lh, rh) or abs(lh - rh) > 0.1 * max(lh, rh):
                continue
            gap = right.quad[[0, 3], 0].mean() - left.quad[[1, 2], 0].mean()
            overlap = min(left.quad[[2, 3], 1].mean(), right.quad[[2, 3], 1].mean()) - max(
                left.quad[[0, 1], 1].mean(), right.quad[[0, 1], 1].mean()
            )
            if not -0.04 * lh <= gap <= 0.12 * lh or overlap < 0.8 * max(lh, rh):
                continue
            quad = order_quad(np.array([left.quad[0], right.quad[1], right.quad[2], left.quad[3]], np.float32))
            ratio = quad_shape(quad)[2]
            fit, kind = aspect_fit(ratio)
            if kind != "booklet" or fit < 0.6:
                continue
            score = min(1.0, (left.score + right.score) / 2 + 0.06)
            detail = {
                "aspect": round(fit, 3),
                "edge_support": min(left.detail["edge_support"], right.detail["edge_support"]),
                "ratio": round(ratio, 3),
                "panels": 2,
            }
            merged.append(CropCandidate(quad, score, "booklet", "booklet-merge", detail))
    boosted = []
    for booklet in candidates:
        if booklet.kind != "booklet":
            boosted.append(booklet)
            continue
        bw = quad_shape(booklet.quad)[0]
        cx = booklet.quad[:, 0].mean()
        halves: dict[str, float] = {}
        for panel in panels:
            pw = quad_shape(panel.quad)[0]
            if not 0.3 * bw <= pw <= 0.62 * bw or _contains(booklet.quad, panel.quad) < 0.8:
                continue
            half = "left" if panel.quad[:, 0].mean() < cx else "right"
            halves[half] = max(halves.get(half, 0.0), panel.score)
        if len(halves) == 2:
            score = max(booklet.score, min(1.0, max(halves.values()) + 0.02))
            booklet = replace(booklet, score=score, detail={**booklet.detail, "panels": 2})
        boosted.append(booklet)
    return sorted(boosted + merged, key=lambda c: c.score, reverse=True)


def choose_card(candidates: list[CropCandidate], prefer_inner: bool = False, min_score: float = 0.55) -> CropCandidate | None:
    """Best candidate; a card nested inside a toploader / slab / sleeve shell wins over the shell."""
    if not candidates or candidates[0].score < min_score:
        return None
    best = candidates[0]
    best_area = abs(cv2.contourArea(best.quad))
    for other in candidates[1:12]:
        area = abs(cv2.contourArea(other.quad))
        if not (0.35 if prefer_inner else 0.55) * best_area <= area <= 0.93 * best_area:
            continue
        if _contains(best.quad, other.quad) < 0.97 or other.detail["edge_support"] < 0.55:
            continue
        shell_like = best.detail["aspect"] < 0.92 or prefer_inner
        if (
            shell_like
            and other.detail["aspect"] > best.detail["aspect"] + 0.04
            and other.score >= best.score - (0.12 if prefer_inner else 0.06)
        ):
            best, best_area = other, area
    return best


def warp_quad(image: np.ndarray, quad: np.ndarray, ratio: float | None = None) -> np.ndarray:
    """Perspective-correct `quad`; with `ratio` the output is forced to that long/short ratio."""
    tl, tr, br, bl = order_quad(quad)
    width = max(np.linalg.norm(br - bl), np.linalg.norm(tr - tl))
    height = max(np.linalg.norm(tr - br), np.linalg.norm(tl - bl))
    if ratio is not None:
        if width >= height:
            height = width / ratio
        else:
            width = height / ratio
    out_w, out_h = max(2, int(round(width))), max(2, int(round(height)))
    dst = np.array([[0, 0], [out_w - 1, 0], [out_w - 1, out_h - 1], [0, out_h - 1]], dtype=np.float32)
    matrix = cv2.getPerspectiveTransform(np.array([tl, tr, br, bl], dtype=np.float32), dst)
    return cv2.warpPerspective(image, matrix, (out_w, out_h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)


def refine_corners_subpix(image: np.ndarray, quad: np.ndarray, max_move: float = 12.0) -> np.ndarray:
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    pts = quad.reshape(-1, 1, 2).astype(np.float32).copy()
    try:
        cv2.cornerSubPix(gray, pts, (10, 10), (-1, -1), (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 30, 0.01))
    except cv2.error:
        return quad
    refined = pts.reshape(-1, 2)
    moved = np.linalg.norm(refined - quad, axis=1)
    return np.where((moved < max_move)[:, None], refined, quad).astype(np.float32)


def auto_trim_white_border(image: np.ndarray, thresh: int = 242) -> np.ndarray:
    """Cut a thin leftover white scanner border; never trims into the card."""
    mask = cv2.morphologyEx(
        (cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) < thresh).astype(np.uint8), cv2.MORPH_CLOSE, np.ones((15, 15), np.uint8)
    )
    ys, xs = np.where(mask > 0)
    if len(xs) == 0:
        return image
    h, w = image.shape[:2]
    x0, x1, y0, y1 = xs.min(), xs.max(), ys.min(), ys.max()
    if x0 > w * 0.06 or y0 > h * 0.06 or (w - 1 - x1) > w * 0.06 or (h - 1 - y1) > h * 0.06:
        return image
    x0, y0, x1, y1 = max(0, x0 - 2), max(0, y0 - 2), min(w - 1, x1 + 2), min(h - 1, y1 + 2)
    if (x1 - x0) < w * 0.85 or (y1 - y0) < h * 0.85:
        return image
    return image[y0 : y1 + 1, x0 : x1 + 1]


def estimate_tilt_conservative(image: np.ndarray) -> tuple[float, str]:
    """v5.1 rule: rotate only if top and bottom bands agree within 0.6 deg and 0.3 <= |median| <= 2.5."""
    h, w = image.shape[:2]
    bands: list[list[float]] = [[], []]
    for store, (y0, y1) in zip(bands, ((0.02, 0.16), (0.82, 0.98)), strict=True):
        roi = cv2.cvtColor(image[int(h * y0) : int(h * y1)], cv2.COLOR_BGR2GRAY)
        lines = cv2.HoughLinesP(cv2.Canny(roi, 50, 150), 1, np.pi / 360, threshold=120, minLineLength=int(w * 0.45), maxLineGap=15)
        for x1, y1_, x2, y2 in lines[:, 0] if lines is not None else []:
            angle = math.degrees(math.atan2(y2 - y1_, x2 - x1))
            if abs(angle) < 4 and math.hypot(x2 - x1, y2 - y1_) > w * 0.40:
                store.append(angle)
    top, bottom = bands
    if not top or not bottom:
        return 0.0, f"need top+bottom lines (top {len(top)}, bottom {len(bottom)})"
    tm, bm = float(np.median(top)), float(np.median(bottom))
    if abs(tm - bm) > 0.60:
        return 0.0, f"top {tm:.2f} vs bottom {bm:.2f} disagree"
    median = float(np.median(top + bottom))
    if not 0.30 <= abs(median) <= 2.50:
        return 0.0, f"median {median:.2f} outside 0.3-2.5"
    return median, f"top {tm:.2f} bottom {bm:.2f} agree"


def rotate_small(image: np.ndarray, angle: float) -> np.ndarray:
    if abs(angle) < 0.05:
        return image
    h, w = image.shape[:2]
    matrix = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    return cv2.warpAffine(image, matrix, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)


def smart_crop(image: np.ndarray, override: dict[str, Any] | None = None) -> tuple[np.ndarray, dict[str, Any]]:
    """Find, rectify and trim the card. Returns (card image, crop report)."""
    ov = override or {}
    h, w = image.shape[:2]
    offset = np.zeros(2, np.float32)
    work = image
    report: dict[str, Any] = {}
    if ov.get("crop"):
        x0, y0, x1, y1 = (float(v) / 1000 for v in ov["crop"])
        px0, py0, px1, py1 = int(x0 * w), int(y0 * h), int(x1 * w), int(y1 * h)
        ew, eh = px1 - px0, py1 - py0
        px0, py0 = max(0, px0 - int(ew * 0.02)), max(0, py0 - int(eh * 0.02))
        px1, py1 = min(w, px1 + int(ew * 0.02)), min(h, py1 + int(eh * 0.02))
        work = image[py0:py1, px0:px1]
        offset = np.array([px0, py0], np.float32)
        report["user_crop"] = [px0, py0, px1, py1]
    forced = ov.get("type")
    if ov.get("quad") is not None:
        quad = np.array([[x * w, y * h] for x, y in ov["quad"]], dtype=np.float32)
        ratio = quad_shape(order_quad(quad))[2]
        aspect, kind = aspect_fit(ratio)
        chosen = CropCandidate(order_quad(quad), 1.0, kind, "manual-quad", {"ratio": round(ratio, 3), "aspect": round(aspect, 3)})
        offset = np.zeros(2, np.float32)
        work = image
    elif forced == "fullframe":
        chosen = None
    else:
        chosen, candidates, scale = detect_card(work, prefer_inner=forced == "slab")
        if chosen is not None:
            chosen = replace(chosen, quad=(chosen.quad / scale).astype(np.float32))
        report["candidates"] = len(candidates)
    if chosen is None:
        if forced == "diecut":
            return _diecut_crop(work, report)
        angle, note = estimate_tilt_conservative(work)
        card = rotate_small(work, angle)
        report.update({"method": "full-frame", "type": "fullframe", "score": 0.0, "deskew_deg": round(angle, 2), "deskew_note": note})
        return card, report
    quad = refine_corners_subpix(work, chosen.quad) if chosen.method != "manual-quad" else chosen.quad
    centroid = quad.mean(axis=0, keepdims=True)
    quad = (quad + (centroid - quad) * 0.004).astype(np.float32)
    kind = forced or ("booklet" if chosen.kind == "booklet" else "rectangular")
    if ov.get("keep_aspect") and kind == "rectangular":
        kind = "booklet"
    if kind == "diecut":
        return _diecut_crop(work, report)
    ratio_err = abs(chosen.detail.get("ratio", CARD_RATIO) - (BOOKLET_RATIO if kind == "booklet" else CARD_RATIO))
    target = (BOOKLET_RATIO if kind == "booklet" else CARD_RATIO) if ratio_err < 0.12 * CARD_RATIO else None
    card = warp_quad(work, quad, ratio=target)
    if kind in ("rectangular", "slab"):
        card = auto_trim_white_border(card)
    full_quad = quad + offset
    report.update(
        {
            "method": chosen.method,
            "type": kind,
            "score": round(chosen.score, 3),
            "quad": [[round(float(x), 1), round(float(y), 1)] for x, y in full_quad],
            "quad_1000": [[int(x / w * 1000), int(y / h * 1000)] for x, y in full_quad],
            "exact_ratio": target is not None,
            **chosen.detail,
        }
    )
    return card, report


def _diecut_crop(work: np.ndarray, report: dict[str, Any]) -> tuple[np.ndarray, dict[str, Any]]:
    """Die-cut: keep the natural silhouette, crop to its bounding box, no warp."""
    mask = _background_mask(_fit_long(work, 1024))
    scale = max(work.shape[:2]) / max(mask.shape[:2])
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        report.update({"method": "diecut-fullframe", "type": "diecut", "score": 0.0})
        return work, report
    x, y, bw, bh = (int(round(v * scale)) for v in cv2.boundingRect(max(contours, key=cv2.contourArea)))
    pad = int(0.01 * max(bw, bh))
    H, W = work.shape[:2]
    report.update({"method": "diecut-bbox", "type": "diecut", "score": 0.6, "bbox": [x, y, x + bw, y + bh]})
    return work[max(0, y - pad) : min(H, y + bh + pad), max(0, x - pad) : min(W, x + bw + pad)], report


# ============================================================== orientation


_ocr_engine = None


def _ocr_score(image: np.ndarray) -> float:
    global _ocr_engine
    if _ocr_engine is None:
        from rapidocr_onnxruntime import RapidOCR

        _ocr_engine = RapidOCR()
    result, _ = _ocr_engine(image, use_cls=False)
    score = 0.0
    for box, text, conf in result or []:
        xs, ys = [p[0] for p in box], [p[1] for p in box]
        if (max(xs) - min(xs)) >= (max(ys) - min(ys)) and float(conf) >= 0.6:
            score += len(str(text).strip()) * float(conf)
    return score


def ocr_available() -> bool:
    try:
        import rapidocr_onnxruntime  # noqa: F401
    except ImportError:
        return False
    return True


def apply_rotation(image: np.ndarray, rotation: str | None) -> np.ndarray:
    codes = {"CW": cv2.ROTATE_90_CLOCKWISE, "CCW": cv2.ROTATE_90_COUNTERCLOCKWISE, "180": cv2.ROTATE_180}
    return cv2.rotate(image, codes[rotation]) if rotation in codes else image


def edge_orientation_scores(image: np.ndarray) -> dict[str, float]:
    gray = cv2.resize(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), (400, 400))
    scores = {}
    for name in ROTATIONS:
        rotated = apply_rotation(gray, name)
        gx = cv2.Sobel(rotated, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(rotated, cv2.CV_32F, 0, 1, ksize=3)
        scores[name] = round(float(np.mean(np.abs(gy)) / (np.mean(np.abs(gx)) + 1e-6)), 3)
    return scores


def detect_orientation(image: np.ndarray, mode: str = "auto") -> tuple[str | None, dict[str, Any]]:
    """Returns (rotation to apply or None, report). Rotates only on a clear margin."""
    if mode == "keep":
        return None, {"mode": "keep"}
    if mode in ("auto", "ocr") and ocr_available():
        small = _fit_long(image, 960)
        scores = {name: round(_ocr_score(apply_rotation(small, name)), 1) for name in ROTATIONS}
        best = max(scores, key=lambda k: scores[k])
        rotate = best if best != "0" and scores[best] >= max(15.0, 1.6 * scores["0"]) else None
        return rotate, {"mode": "ocr", "scores": scores, "rotate": rotate}
    if mode == "ocr":
        return None, {"mode": "ocr-unavailable"}
    scores = edge_orientation_scores(image)
    if mode == "edges":
        best_90 = "CW" if scores["CW"] >= scores["CCW"] else "CCW"
        rotate = best_90 if scores[best_90] > scores["0"] * 1.5 else None
        return rotate, {"mode": "edges", "scores": scores, "rotate": rotate}
    return None, {"mode": "keep (no OCR installed)", "edge_scores": scores}


# ============================================================== tile restoration


def restore_patch(
    bgr: np.ndarray, mask: np.ndarray, noise_sigma: float, refine_mode: RefinementMode, inpaint: bool, clahe_blend: float, sharpen: float
) -> tuple[np.ndarray, bytes]:
    work = bgr.copy()
    has_damage = inpaint and np.count_nonzero(mask) > 0
    if has_damage:
        work = cv2.inpaint(work, mask, inpaintRadius=3, flags=cv2.INPAINT_TELEA)
    if noise_sigma > 3.0:
        strength = float(np.clip(noise_sigma * 0.85, 3.0, 12.0))
        work = cv2.fastNlMeansDenoisingColored(work, None, h=strength, hColor=strength, templateWindowSize=7, searchWindowSize=21)
    elif noise_sigma > 1.5:
        work = cv2.bilateralFilter(work, 5, 25, 25)
    l_ch, a_ch, b_ch = cv2.split(cv2.cvtColor(work, cv2.COLOR_BGR2LAB))
    l_eq = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(4, 4)).apply(l_ch)
    work = cv2.cvtColor(cv2.merge([cv2.addWeighted(l_ch, 1 - clahe_blend, l_eq, clahe_blend, 0), a_ch, b_ch]), cv2.COLOR_LAB2BGR)
    work = _unsharp(_unsharp(work, 1.5, sharpen), 1.0, sharpen / 3)
    if has_damage and noise_sigma > 3.0:
        magic = MAGIC_COMPOSITE
    elif has_damage:
        magic = MAGIC_INPAINT
    elif refine_mode == "ADD":
        magic = MAGIC_DENOISE
    else:
        magic = MAGIC_RESTORED
    return work, magic


def feather_weight_map(h: int, w: int, overlap: int) -> np.ndarray:
    """Raised-cosine feather so overlapping tiles blend without seams."""
    if overlap <= 0:
        return np.ones((h, w, 1), dtype=np.float32)

    def axis(length: int) -> np.ndarray:
        weights = np.ones(length, dtype=np.float32)
        edge = min(overlap, length // 2)
        if edge > 0:
            ramp = 0.5 * (1.0 - np.cos(np.pi * np.arange(1, edge + 1) / (edge + 1)))
            weights[:edge], weights[-edge:] = ramp, ramp[::-1]
        return weights

    return (axis(h)[:, None] * axis(w)[None, :])[..., None]


@dataclass
class RestoreOptions:
    min_tile_size: int = 128
    max_depth: int = 2
    overlap: int = 24
    cull_detail: float = 80.0
    cull_noise: float = 1.0
    cull_damage: float = 0.0005
    inpaint: bool = False
    refine: RefinementMode = "REPLACE"


class TileRestorer:
    """Quadtree HLOD restoration: cull flat clean tiles, restore the rest, feather-blend overlaps."""

    def __init__(self, opts: RestoreOptions):
        self.opts = opts

    def _build(self, image: np.ndarray, mask: np.ndarray, bounds: BoundingBox2D, level: int, tile_id: str) -> TileNode:
        o = self.opts
        patch = image[bounds.y0 : bounds.y1, bounds.x0 : bounds.x1]
        gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
        detail = float(cv2.Laplacian(gray, cv2.CV_32F).var())
        noise = estimate_noise_sigma(gray)
        mask_patch = mask[bounds.y0 : bounds.y1, bounds.x0 : bounds.x1]
        damage = float(np.count_nonzero(mask_patch)) / max(mask_patch.size, 1)
        needs_work = detail >= o.cull_detail or noise >= o.cull_noise or (o.inpaint and damage >= o.cull_damage)
        node = TileNode(
            tile_id,
            bounds,
            level,
            (noise * 2 + damage * 500 + math.sqrt(detail) * 0.1) / (level + 1),
            o.refine,
            MAGIC_RESTORED if needs_work else None,
            damage,
            noise,
        )
        if needs_work and level < o.max_depth and bounds.width >= o.min_tile_size * 2 and bounds.height >= o.min_tile_size * 2:
            mx, my = bounds.x0 + bounds.width // 2, bounds.y0 + bounds.height // 2
            quads = [
                (bounds.x0, bounds.y0, mx, my),
                (mx, bounds.y0, bounds.x1, my),
                (bounds.x0, my, mx, bounds.y1),
                (mx, my, bounds.x1, bounds.y1),
            ]
            node.children = [self._build(image, mask, BoundingBox2D(*q), level + 1, f"{tile_id}_{i}") for i, q in enumerate(quads)]
        return node

    def restore(
        self, image: np.ndarray, clahe_blend: float, sharpen: float, export_dir: Path | None = None
    ) -> tuple[np.ndarray, dict[str, Any]]:
        o = self.opts
        h, w = image.shape[:2]
        mask = detect_damage_mask(image) if o.inpaint else np.zeros((h, w), np.uint8)
        root = self._build(image, mask, BoundingBox2D(0, 0, w, h), 0, "root")
        accum = np.zeros((h, w, 3), np.float32)
        weight = np.zeros((h, w, 1), np.float32)
        stats = {"tiles_processed": 0, "tiles_culled": 0}
        if export_dir is not None:
            (export_dir / "tiles").mkdir(parents=True, exist_ok=True)

        def visit(node: TileNode) -> None:
            if node.children and node.refine == "REPLACE":
                for child in node.children:
                    visit(child)
                return
            b = node.bounds
            if node.magic is None:
                stats["tiles_culled"] += 1
                accum[b.y0 : b.y1, b.x0 : b.x1] += image[b.y0 : b.y1, b.x0 : b.x1].astype(np.float32)
                weight[b.y0 : b.y1, b.x0 : b.x1] += 1.0
                return
            x0, y0 = max(0, b.x0 - o.overlap), max(0, b.y0 - o.overlap)
            x1, y1 = min(w, b.x1 + o.overlap), min(h, b.y1 + o.overlap)
            patch, magic = restore_patch(
                image[y0:y1, x0:x1], mask[y0:y1, x0:x1], node.noise_sigma, node.refine, o.inpaint, clahe_blend, sharpen
            )
            node.magic = magic
            stats["tiles_processed"] += 1
            feather = feather_weight_map(y1 - y0, x1 - x0, o.overlap)
            accum[y0:y1, x0:x1] += patch.astype(np.float32) * feather
            weight[y0:y1, x0:x1] += feather
            if export_dir is not None:
                ok, png = cv2.imencode(".png", patch)
                if ok:
                    blob = pack_tile_binary(
                        magic,
                        {"bounds": [x0, y0, x1, y1], "noiseSigma": round(node.noise_sigma, 4), "overlap": o.overlap},
                        {"tileId": node.tile_id, "level": node.level, "damageScore": round(node.damage_score, 4), "refine": node.refine},
                        png.tobytes(),
                    )
                    (export_dir / "tiles" / f"{node.tile_id}.{magic.decode()}").write_bytes(blob)
            if node.children and node.refine == "ADD":
                for child in node.children:
                    visit(child)

        visit(root)
        uncovered = weight[..., 0] == 0
        result = accum / np.maximum(weight, 1e-6)
        result[uncovered] = image[uncovered].astype(np.float32)
        manifest = {
            "asset": {"version": VERSION, "generator": "PhotoTiles"},
            "geometricError": round(root.geometric_error, 4),
            "stats": stats,
            "root": root.to_manifest_dict(),
        }
        if export_dir is not None:
            (export_dir / "tileset.json").write_text(json.dumps(manifest, indent=2))
        return np.clip(result, 0, 255).astype(np.uint8), manifest


def restore_card(
    image: np.ndarray,
    side: str,
    restorer: TileRestorer,
    gentle: bool | None = None,
    blurry: bool = False,
    brightness: float = 0.0,
    contrast: float = 1.0,
    reference: Sequence[tuple[float, float]] | None = None,
    export_dir: Path | None = None,
) -> tuple[np.ndarray, dict[str, Any]]:
    holo = detect_holo(image)
    gentle = holo if gentle is None else gentle
    work = image
    if blurry:
        work = cv2.fastNlMeansDenoisingColored(work, None, h=6, hColor=6, templateWindowSize=7, searchWindowSize=21)
    work = auto_levels(white_balance_grayworld(work), 1.0)
    if brightness or contrast != 1.0:
        work = np.clip((work.astype(np.float32) - 127) * contrast + 127 + brightness * 100, 0, 255).astype(np.uint8)
    work, manifest = restorer.restore(work, clahe_blend=0.20 if gentle else 0.35, sharpen=0.6 if gentle else 0.9, export_dir=export_dir)
    if reference is not None:
        work = reinhard_match(work, reference, 0.65)
    hsv = cv2.cvtColor(work, cv2.COLOR_BGR2HSV).astype(np.float32)
    hsv[:, :, 1] = np.clip(hsv[:, :, 1] * (1.05 if gentle else 1.10), 0, 255)
    work = cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2BGR)
    if side == "back":
        l_ch, a_ch, b_ch = cv2.split(cv2.cvtColor(work, cv2.COLOR_BGR2LAB))
        l_ch = cv2.addWeighted(l_ch, 1.30, cv2.GaussianBlur(l_ch, (0, 0), 1.0), -0.30, 0)
        work = cv2.cvtColor(cv2.merge([l_ch, a_ch, b_ch]), cv2.COLOR_LAB2BGR)
    info = {
        "gentle": bool(gentle),
        "holo_detected": bool(holo),
        "blurry": blurry,
        "side_mode": "back_text_preserving" if side == "back" else "front_foil_safe",
    }
    info["tiles"] = manifest["stats"]
    info["reference_match"] = reference is not None
    return work, info


# ============================================================== final framing


def frame_card(card: np.ndarray, keep_aspect: bool, margin: float = 0.015) -> tuple[np.ndarray, tuple[int, int, int, int]]:
    """Return (canvas filled with border colour, inner box) for exact 1050x1470 / 1470x1050 output.

    keep_aspect: long side 1470, natural aspect (booklets, die-cuts)."""
    h, w = card.shape[:2]
    portrait = h >= w
    if keep_aspect:
        cw, ch = (round(FINAL_LONG * w / h), FINAL_LONG) if portrait else (FINAL_LONG, round(FINAL_LONG * h / w))
    else:
        cw, ch = (FINAL_SHORT, FINAL_LONG) if portrait else (FINAL_LONG, FINAL_SHORT)
    mw, mh = round(cw * margin), round(ch * margin)
    box_w, box_h = cw - 2 * mw, ch - 2 * mh
    scale = min(box_w / w, box_h / h)
    iw, ih = max(1, round(w * scale)), max(1, round(h * scale))
    x0, y0 = (cw - iw) // 2, (ch - ih) // 2
    border = np.concatenate([card[0], card[-1], card[:, 0], card[:, -1]])
    canvas = np.empty((ch, cw, 3), np.uint8)
    canvas[:] = np.median(border, axis=0).astype(np.uint8)
    return canvas, (x0, y0, iw, ih)


def resize_to(card: np.ndarray, size: tuple[int, int]) -> np.ndarray:
    iw, ih = size
    interp = cv2.INTER_AREA if iw * ih < card.shape[0] * card.shape[1] else cv2.INTER_LANCZOS4
    return cv2.resize(card, (iw, ih), interpolation=interp)


# ============================================================== per side


@dataclass
class EngineOptions:
    restore: bool = True
    orient: str = "auto"
    gentle: bool | None = None
    margin: float = 0.015
    fmt: str = "png"
    export_tiles: bool = False
    tiles: RestoreOptions = field(default_factory=RestoreOptions)
    reference: Path | None = None


class PhotoTiles:
    def __init__(self, opts: EngineOptions):
        self.opts = opts
        self.restorer = TileRestorer(opts.tiles)
        self._refs: dict[str, list[tuple[float, float]]] = {}

    def _reference(self, path: str | Path | None) -> list[tuple[float, float]] | None:
        if not path:
            return None
        key = str(path)
        if key not in self._refs:
            card, _ = smart_crop(load_image_any(Path(path)))
            self._refs[key] = lab_stats(card)
        return self._refs[key]

    def process_side(
        self, image: np.ndarray, side: str, override: dict[str, Any] | None = None, export_dir: Path | None = None
    ) -> tuple[np.ndarray, dict[str, Any]]:
        ov = override or {}
        before = image_metrics(image, graph=False)
        card, crop = smart_crop(image, ov)
        rotation = ov.get("rotate")
        if rotation in (None, "auto"):
            rotation, orient = detect_orientation(card, "auto" if ov.get("rotate") == "auto" else self.opts.orient)
        else:
            rotation = None if str(rotation) == "0" else str(rotation)
            orient = {"mode": "override", "rotate": rotation}
        card = apply_rotation(card, rotation)
        keep = crop["type"] in ("booklet", "diecut") or bool(ov.get("keep_aspect"))
        canvas, (x0, y0, iw, ih) = frame_card(card, keep, self.opts.margin)
        inner = resize_to(card, (iw, ih))
        report: dict[str, Any] = {"side": side, "crop": crop, "orientation": orient, "before": before}
        if self.opts.restore:
            gentle = ov.get("gentle", self.opts.gentle)
            reference = self._reference(ov.get("reference") or self.opts.reference)
            report["before_card"] = image_metrics(inner)
            inner, info = restore_card(
                inner,
                side,
                self.restorer,
                gentle=gentle,
                blurry=bool(ov.get("blurry")),
                brightness=float(ov.get("brightness", 0.0)),
                contrast=float(ov.get("contrast", 1.0)),
                reference=reference,
                export_dir=export_dir if self.opts.export_tiles else None,
            )
            report["restore"] = info
        canvas[y0 : y0 + ih, x0 : x0 + iw] = inner
        report["after"] = image_metrics(canvas)
        report["final_size"] = [int(canvas.shape[1]), int(canvas.shape[0])]
        return canvas, report


# ============================================================== front / back pairing

SIDE_PATTERNS = [
    (re.compile(r"(?i)^(.+?)[_\-\s](front|frontside|obverse)$"), "front"),
    (re.compile(r"(?i)^(.+?)[_\-\s](back|backside|rear|reverse)$"), "back"),
    (re.compile(r"(?i)^(.+?)[_\-\s]f$"), "front"),
    (re.compile(r"(?i)^(.+?)[_\-\s]b$"), "back"),
]


def parse_side(stem: str) -> tuple[str, str | None]:
    for pattern, side in SIDE_PATTERNS:
        match = pattern.match(stem.strip())
        if match and match.group(1).strip("_- "):
            return match.group(1).strip("_- "), side
    return stem, None


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_\-]+", "_", text).strip("_")[:80] or "card"


@dataclass
class CardPair:
    card_id: str
    front: Path | None
    back: Path | None

    @property
    def paths(self) -> list[Path]:
        return [p for p in (self.front, self.back) if p is not None]

    @property
    def size_bytes(self) -> int:
        return sum(p.stat().st_size for p in self.paths)


def collect_inputs(inputs: Iterable[Path]) -> list[Path]:
    paths: list[Path] = []
    for item in inputs:
        if item.is_dir():
            for root, _dirs, files in os.walk(item):
                paths.extend(Path(root) / f for f in files if Path(f).suffix.lower() in IMAGE_EXTS)
        elif item.is_file() and item.suffix.lower() in IMAGE_EXTS:
            paths.append(item)
    seen: set[Path] = set()
    unique = []
    for p in sorted(paths, key=lambda p: (str(p.parent), p.name)):
        if p.resolve() not in seen:
            seen.add(p.resolve())
            unique.append(p)
    return unique


def pair_files(paths: list[Path], pairing: str = "auto", swap: bool = False) -> list[CardPair]:
    """Filename pairing (name_front / name_back), sequential fallback for the rest. No count limit."""
    if pairing == "none":
        return [CardPair(_slug(p.stem), p, None) for p in paths]
    pairs: list[CardPair] = []
    unpaired: list[Path] = list(paths) if pairing == "sequential" else []
    if pairing == "auto":
        groups: dict[str, dict[str, Path]] = {}
        for p in paths:
            base, side = parse_side(p.stem)
            if side is None or side in groups.setdefault(base, {}):
                unpaired.append(p)
            else:
                groups[base][side] = p
        for base, sides in groups.items():
            if sides:
                front, back = sides.get("front"), sides.get("back")
                pairs.append(CardPair(_slug(base), back if swap else front, front if swap else back))
    if pairing == "auto":
        pairs.extend(CardPair(_slug(p.stem), p, None) for p in unpaired)
        return pairs
    for index in range(0, len(unpaired), 2):
        front = unpaired[index]
        back = unpaired[index + 1] if index + 1 < len(unpaired) else None
        if swap and back is not None:
            front, back = back, front
        pairs.append(CardPair(f"card_{len(pairs) + 1:03d}" if back is not None else _slug(front.stem), front, back))
    return pairs


def plan_batches(pairs: list[CardPair], limit_bytes: int) -> list[list[CardPair]]:
    """Greedy pack pairs into batches of at most `limit_bytes` input; a pair is never split."""
    batches: list[list[CardPair]] = []
    current: list[CardPair] = []
    used = 0
    for pair in pairs:
        size = pair.size_bytes
        if current and used + size > limit_bytes:
            batches.append(current)
            current, used = [], 0
        current.append(pair)
        used += size
    if current:
        batches.append(current)
    return batches


class CappedZip:
    """Writes card folders into zip parts no larger than `limit_bytes`; one card never spans parts."""

    def __init__(self, base: Path, limit_bytes: int):
        self.base, self.limit = base, limit_bytes
        self.parts: list[Path] = []
        self._zip: zipfile.ZipFile | None = None
        self._used = 0

    def _open(self) -> None:
        if self._zip is not None:
            self._zip.close()
        index = len(self.parts) + 1
        path = self.base.with_name(self.base.name + ("" if index == 1 else f"_part{index}") + ".zip")
        self.parts.append(path)
        self._zip = zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6)
        self._used = 0

    def add_group(self, files: list[tuple[Path, str]]) -> None:
        size = sum(p.stat().st_size for p, _ in files)
        if self._zip is None or (self._used and self._used + size > self.limit):
            self._open()
        assert self._zip is not None
        for path, arcname in files:
            compress = zipfile.ZIP_STORED if path.suffix.lower() in (".png", ".jpg", ".webp") else zipfile.ZIP_DEFLATED
            self._zip.write(path, arcname, compress_type=compress)
        self._used += size

    def close(self) -> list[Path]:
        if self._zip is not None:
            self._zip.close()
            self._zip = None
        return self.parts


# ============================================================== composites


def make_pair_composite(front: np.ndarray | None, back: np.ndarray | None, card_id: str) -> np.ndarray:
    images = [(img, label) for img, label in ((front, "FRONT"), (back, "BACK")) if img is not None]
    if not images:
        raise ValueError("no images for composite")
    height = max(img.shape[0] for img, _ in images)
    resized = [
        (
            cv2.resize(img, (round(img.shape[1] * height / img.shape[0]), height), interpolation=cv2.INTER_AREA)
            if img.shape[0] != height
            else img,
            label,
        )
        for img, label in images
    ]
    gap, top_h, label_h = 12, 44, 32
    canvas = np.full((top_h + label_h + height, sum(i.shape[1] for i, _ in resized) + gap * (len(resized) - 1), 3), 28, np.uint8)
    cv2.putText(canvas, card_id.replace("_", " ").upper()[:60], (14, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (255, 255, 255), 2)
    x = 0
    for img, label in resized:
        cv2.rectangle(canvas, (x, top_h), (x + img.shape[1], top_h + label_h), (45, 45, 45), -1)
        cv2.putText(canvas, label, (x + 12, top_h + 23), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (255, 255, 255), 2)
        canvas[top_h + label_h :, x : x + img.shape[1]] = img
        x += img.shape[1] + gap
    return canvas


def make_contact_sheet(items: list[tuple[str, np.ndarray]], page: int, per_page: int, title: str) -> np.ndarray:
    cell_w, cell_h, cols = 640, 520, 2
    rows = (per_page + cols - 1) // cols
    sheet = np.full((64 + rows * (cell_h + 16) + 16, cols * (cell_w + 16) + 16, 3), 240, np.uint8)
    cv2.putText(sheet, f"{title} - PAGE {page:03d} - {len(items)} cards", (16, 40), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (20, 20, 20), 2)
    for index, (_, composite) in enumerate(items):
        r, c = divmod(index, cols)
        scale = min(cell_w / composite.shape[1], cell_h / composite.shape[0])
        thumb = cv2.resize(
            composite, (max(1, int(composite.shape[1] * scale)), max(1, int(composite.shape[0] * scale))), interpolation=cv2.INTER_AREA
        )
        x0, y0 = 16 + c * (cell_w + 16), 64 + r * (cell_h + 16)
        sheet[y0 : y0 + thumb.shape[0], x0 : x0 + thumb.shape[1]] = thumb
    return sheet


# ============================================================== overrides


def load_overrides(path: Path | None) -> dict[str, dict[str, Any]]:
    if path is None:
        return {}
    cfg = json.loads(path.read_text())
    if "overrides" in cfg:
        return {str(k): dict(v) for k, v in cfg["overrides"].items()}
    out: dict[str, dict[str, Any]] = {}
    for name, box in cfg.get("bboxes", {}).items():
        out.setdefault(name, {})["crop"] = box
    for name, angle in cfg.get("angles", {}).items():
        if angle:
            out.setdefault(name, {})["rotate"] = angle
    for key, flag in (
        ("diecut", ("type", "diecut")),
        ("fullframe", ("type", "fullframe")),
        ("keep_aspect", ("keep_aspect", True)),
        ("gentle", ("gentle", True)),
    ):
        for name in cfg.get(key, []):
            out.setdefault(name, {})[flag[0]] = flag[1]
    return out


def override_for(path: Path, overrides: dict[str, dict[str, Any]]) -> dict[str, Any]:
    return dict(overrides.get(path.name) or overrides.get(path.stem) or {})


# ============================================================== batch runner


def run_batches(
    inputs: list[Path],
    output: Path,
    opts: EngineOptions,
    batch_mb: float = DEFAULT_BATCH_MB,
    pairing: str = "auto",
    swap: bool = False,
    overrides: dict[str, dict[str, Any]] | None = None,
    per_sheet: int = 4,
    make_zip: bool = True,
    dry_run: bool = False,
) -> dict[str, Any]:
    overrides = overrides or {}
    paths = collect_inputs(inputs)
    pairs = pair_files(paths, pairing=pairing, swap=swap)
    limit = int(batch_mb * 1024 * 1024)
    batches = plan_batches(pairs, limit)
    plan = [
        {
            "batch": f"batch_{index:03d}",
            "input_mb": round(sum(p.size_bytes for p in batch) / 1048576, 2),
            "over_cap": sum(p.size_bytes for p in batch) > limit,
            "cards": [
                {"card_id": p.card_id, "front": p.front.name if p.front else None, "back": p.back.name if p.back else None} for p in batch
            ],
        }
        for index, batch in enumerate(batches, 1)
    ]
    summary: dict[str, Any] = {
        "version": VERSION,
        "images": len(paths),
        "cards": len(pairs),
        "batch_mb": batch_mb,
        "batches": plan,
        "dry_run": dry_run,
    }
    if dry_run:
        return summary
    output.mkdir(parents=True, exist_ok=True)
    engine = PhotoTiles(opts)
    failures: list[dict[str, str]] = []
    sides_done = 0
    for entry, batch in zip(plan, batches, strict=True):
        batch_dir = output / entry["batch"]
        batch_dir.mkdir(parents=True, exist_ok=True)
        report_path = batch_dir / "report.jsonl"
        report_path.write_text("")
        zipper = CappedZip(output / entry["batch"], limit) if make_zip else None
        sheet: list[tuple[str, np.ndarray]] = []
        pages = 0
        log(f"{entry['batch']}: {len(batch)} cards, {entry['input_mb']} MB input")
        for pair in batch:
            card_dir = batch_dir / pair.card_id
            card_dir.mkdir(parents=True, exist_ok=True)
            results: dict[str, np.ndarray] = {}
            card_report: dict[str, Any] = {"card_id": pair.card_id, "batch": entry["batch"]}
            for default_side, path in (("front", pair.front), ("back", pair.back)):
                if path is None:
                    continue
                ov = override_for(path, overrides)
                side = ov.get("side", default_side)
                image = None
                try:
                    image = load_image_any(path)
                    tiles_dir = card_dir / f"tiles_{side}" if opts.export_tiles else None
                    final, report = engine.process_side(image, side, ov, export_dir=tiles_dir)
                    out_path = save_image(card_dir / f"{pair.card_id}_{side}", final, opts.fmt)
                    report.update({"input": str(path), "output": str(out_path)})
                    results[side] = final
                    sides_done += 1
                    log(
                        f"  {pair.card_id} {side}: {report['crop']['method']} ({report['crop']['type']}, score {report['crop']['score']}) "
                        f"rotate={report['orientation'].get('rotate')} -> {out_path.name}"
                    )
                except Exception as exc:
                    report = {"side": side, "input": str(path), "error": f"{type(exc).__name__}: {exc}"}
                    failures.append({"input": str(path), "error": report["error"]})
                    log(f"  {pair.card_id} {side}: FAILED {report['error']}")
                card_report[side] = report
                del image
            if results:
                composite = make_pair_composite(results.get("front"), results.get("back"), pair.card_id)
                card_report["composite"] = str(save_image(card_dir / f"{pair.card_id}_front_back", composite, "jpg"))
                sheet.append((pair.card_id, composite))
            (card_dir / f"{pair.card_id}.json").write_text(json.dumps(card_report, indent=2, default=str))
            with report_path.open("a") as handle:
                handle.write(json.dumps(card_report, default=str) + "\n")
            if zipper is not None:
                zipper.add_group(
                    [(f, f"{pair.card_id}/{f.name}") for f in sorted(card_dir.rglob("*")) if f.is_file() and f.parent == card_dir]
                )
            if len(sheet) >= per_sheet:
                pages += 1
                save_image(
                    batch_dir / f"contact_sheet_page_{pages:03d}",
                    make_contact_sheet(sheet, pages, per_sheet, entry["batch"].upper()),
                    "jpg",
                )
                sheet = []
            results.clear()
            gc.collect()
        if sheet:
            pages += 1
            save_image(
                batch_dir / f"contact_sheet_page_{pages:03d}", make_contact_sheet(sheet, pages, per_sheet, entry["batch"].upper()), "jpg"
            )
        entry["contact_sheets"] = pages
        entry["output_dir"] = str(batch_dir)
        if zipper is not None:
            extras = [(f, f.name) for f in sorted(batch_dir.glob("contact_sheet_page_*.jpg"))] + [(report_path, report_path.name)]
            zipper.add_group(extras)
            entry["zips"] = [{"path": str(p), "mb": round(p.stat().st_size / 1048576, 2)} for p in zipper.close()]
    summary.update({"sides_processed": sides_done, "failures": failures, "output": str(output)})
    (output / "summary.json").write_text(json.dumps(summary, indent=2))
    return summary


# ============================================================== self test (includes spectral geometry checks)


def _sigmoid(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-x)) if x >= 0 else math.exp(x) / (1.0 + math.exp(x))


def softmax_weights(temperature: float, logit_gap: float = math.log(2)) -> tuple[float, float]:
    """Binary softmax state weight w_+ and contrast s_+ = 2w_+ - 1 (s is not +/-1)."""
    if temperature == 0:
        w_plus = 1.0 if logit_gap > 0 else 0.0
    elif math.isinf(temperature):
        w_plus = 0.5
    else:
        w_plus = _sigmoid(logit_gap / temperature)
    return w_plus, 2 * w_plus - 1


def _synthetic_scene(seed: int = 7, landscape: bool = False, tilt: float = 6.0) -> tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(seed)
    h, w = 1200, 1600
    scene = (rng.normal(70, 18, (h, w, 3))).clip(0, 255).astype(np.uint8)
    scene = cv2.GaussianBlur(scene, (0, 0), 3)
    cw, ch = (700, 500) if landscape else (500, 700)
    yy, xx = np.mgrid[0:ch, 0:cw]
    card = np.stack([(120 + 60 * np.sin(xx / 30.0)), (140 + 50 * np.cos(yy / 40.0)), (200 - 0 * xx)], -1).clip(0, 255).astype(np.uint8)
    cv2.rectangle(card, (0, 0), (cw - 1, ch - 1), (245, 245, 245), 18)
    cv2.putText(card, "PHOTOTILES 2026", (60, ch - 60), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (20, 20, 20), 3)
    src = np.array([[0, 0], [cw - 1, 0], [cw - 1, ch - 1], [0, ch - 1]], np.float32)
    center = np.array([w / 2 + 40, h / 2 - 30])
    angle = math.radians(tilt)
    rot = np.array([[math.cos(angle), -math.sin(angle)], [math.sin(angle), math.cos(angle)]])
    dst = ((src - [cw / 2, ch / 2]) @ rot.T + center).astype(np.float32)
    dst[1] += [8, -6]
    matrix = cv2.getPerspectiveTransform(src, dst)
    warped = cv2.warpPerspective(card, matrix, (w, h))
    mask = cv2.warpPerspective(np.full((ch, cw), 255, np.uint8), matrix, (w, h))
    scene[mask > 0] = warped[mask > 0]
    return scene, order_quad(dst)


def selftest() -> dict[str, Any]:
    results: dict[str, Any] = {}
    blob = pack_tile_binary(MAGIC_INPAINT, {"a": 1}, {"tileId": "root"}, b"payload")
    magic, ft, bt, payload = unpack_tile_binary(blob)
    assert (magic, ft, bt, payload) == (MAGIC_INPAINT, {"a": 1}, {"tileId": "root"}, b"payload")
    results["tile_roundtrip"] = True

    for landscape in (False, True):
        scene, truth = _synthetic_scene(landscape=landscape)
        chosen, _, scale = detect_card(scene)
        assert chosen is not None, "no card found in synthetic scene"
        error = float(np.max(np.linalg.norm(order_quad(chosen.quad / scale) - truth, axis=1)))
        assert error < 12, f"corner error {error:.1f}px"
        results[f"crop_corner_error_px_{'landscape' if landscape else 'portrait'}"] = round(error, 2)

    rng = np.random.default_rng(42)
    yy, xx = np.mgrid[0:512, 0:512]
    clean = (
        np.stack([(120 + 60 * np.sin(xx / 40.0)), (110 + 70 * np.cos(yy / 50.0)), (140 + 50 * np.sin((xx + yy) / 60.0))], -1)
        .clip(0, 255)
        .astype(np.uint8)
    )
    noisy = np.clip(clean.astype(np.float32) + rng.normal(0, 12.0, clean.shape), 0, 255).astype(np.uint8)
    restored, manifest = TileRestorer(RestoreOptions(overlap=16)).restore(noisy, clahe_blend=0.0, sharpen=0.0)
    results["denoise_psnr"] = [round(cv2.PSNR(clean, noisy), 2), round(cv2.PSNR(clean, restored), 2)]
    assert cv2.PSNR(clean, restored) > cv2.PSNR(clean, noisy)
    results["tiles"] = manifest["stats"]

    graph = superpixel_graph(clean)
    energy = graph_edge_energy(graph["node_feats"], graph)
    assert energy >= 0
    vals, fiedler = fiedler_vector(graph)
    assert abs(vals[0]) < 1e-6 and fiedler.shape == (graph["n_nodes"],)
    results["graph_energy"] = round(energy, 6)

    b_ref, c_ref = 1.014732, 0.405290
    w_plus, s_plus = softmax_weights(1.0)
    assert abs(w_plus - 2 / 3) < 1e-12 and abs(s_plus - 1 / 3) < 1e-12
    v, signs = np.array([b_ref, -c_ref]), np.array([-1.0, 1.0])
    weights = np.where(signs > 0, w_plus, 1 - w_plus)
    a = float(weights @ v)
    assert abs(a - 25519 / 375000) < 1e-9 and abs(float(np.sum(signs * v)) / float(np.sum((2 * weights - 1) * v)) - 3.0) < 1e-9
    # w_+/(1-w_+) = exp(ln2/tau) = B/C at the balance point, so tau* = ln2/ln(B/C); log2(B/C) is 1/tau*.
    tau_star = math.log(2) / math.log(b_ref / c_ref)
    w_star, _ = softmax_weights(tau_star)
    assert abs(tau_star - 0.755245787452) < 1e-9 and abs((1 - w_star) * b_ref - w_star * c_ref) < 1e-12
    assert abs(1 / tau_star - 1.324072264440) < 1e-9
    results["spectral_softmax_identities"] = True

    names = [Path(n) for n in ("a_front.jpg", "a_back.jpg", "IMG_1.jpg", "IMG_2.jpg", "solo_front.jpg")]
    pairs = pair_files(names)
    assert [(p.card_id, p.front and p.front.name, p.back and p.back.name) for p in pairs][:2] == [
        ("a", "a_front.jpg", "a_back.jpg"),
        ("solo", "solo_front.jpg", None),
    ]
    results["pairing"] = [p.card_id for p in pairs]
    return results


# ============================================================== API (optional)


def create_app() -> Any:
    from fastapi import FastAPI, File, Form, HTTPException, UploadFile
    from fastapi.responses import FileResponse

    app = FastAPI(title="PhotoTiles")
    root = Path(tempfile.mkdtemp(prefix="phototiles_"))
    jobs: dict[str, dict[str, Any]] = {}

    @app.post("/api/analyze")
    async def analyze(files: list[UploadFile] = File(...)) -> dict[str, Any]:
        out = []
        for upload in files:
            image = load_image_any(await upload.read(), upload.filename)
            _, crop = smart_crop(image)
            out.append({"file": upload.filename, "crop": crop})
        return {"files": out}

    @app.post("/api/process")
    async def process(
        files: list[UploadFile] = File(...), overrides: str = Form("{}"), batch_mb: float = Form(DEFAULT_BATCH_MB)
    ) -> dict[str, Any]:
        import uuid

        job = uuid.uuid4().hex[:10]
        src, dst = root / job / "in", root / job / "out"
        src.mkdir(parents=True)
        for upload in files:
            (src / Path(upload.filename or "image.jpg").name).write_bytes(await upload.read())
        ov = json.loads(overrides or "{}")
        summary = run_batches([src], dst, EngineOptions(), batch_mb=batch_mb, overrides=ov.get("overrides", ov))
        jobs[job] = summary
        return {"job_id": job, **summary}

    @app.get("/api/job/{job_id}")
    async def job_status(job_id: str) -> dict[str, Any]:
        if job_id not in jobs:
            raise HTTPException(404, "job not found")
        return jobs[job_id]

    @app.get("/api/download/{job_id}/{name}")
    async def download(job_id: str, name: str) -> FileResponse:
        path = root / job_id / "out" / Path(name).name
        if job_id not in jobs or not path.is_file() or path.suffix != ".zip":
            raise HTTPException(404, "zip not found")
        return FileResponse(path, filename=path.name)

    return app


# ============================================================== CLI


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="PhotoTiles - smart crop and restore trading card photos in front/back batches")
    p.add_argument("inputs", nargs="*", type=Path, help="image files and/or folders (searched recursively)")
    p.add_argument("-o", "--output", type=Path, help="output folder")
    p.add_argument("--batch-mb", type=float, default=DEFAULT_BATCH_MB, help="max input MB per batch and per output zip (default 30)")
    p.add_argument(
        "--pairing",
        choices=("auto", "sequential", "none"),
        default="auto",
        help="auto: *_front/*_back names; sequential: front,back,front,back",
    )
    p.add_argument("--swap", action="store_true", help="photos were shot back first")
    p.add_argument("--overrides", type=Path, help="per-file overrides JSON (v7 or v6 layout)")
    p.add_argument("--orient", choices=("auto", "ocr", "edges", "keep"), default="auto", help="auto: OCR text direction when installed")
    p.add_argument("--model", type=Path, default=DEFAULT_MODEL, help="YOLO-seg card model (ONNX) used alongside the OpenCV detectors")
    p.add_argument("--no-model", action="store_true", help="OpenCV detectors only")
    p.add_argument("--gentle", choices=("auto", "on", "off"), default="auto", help="gentle foil-safe restore (auto: holo detection)")
    p.add_argument("--reference", type=Path, help="clean scan to colour-match every card toward")
    p.add_argument("--inpaint", action="store_true", help="inpaint small scratches / dust (large glare blobs are kept)")
    p.add_argument("--no-restore", action="store_true", help="smart crop + framing only")
    p.add_argument("--format", choices=("png", "jpg", "webp"), default="png")
    p.add_argument("--margin", type=float, default=0.015, help="uniform margin around the card (fraction)")
    p.add_argument("--export-tiles", action="store_true", help="write tileset.json + binary tiles per side")
    p.add_argument("--min-tile-size", type=int, default=128)
    p.add_argument("--max-depth", type=int, default=2)
    p.add_argument("--overlap", type=int, default=24)
    p.add_argument("--pairs-per-sheet", type=int, default=4)
    p.add_argument("--no-zip", action="store_true")
    p.add_argument("--dry-run", action="store_true", help="print the pairing and batch plan, write nothing")
    p.add_argument("--json", action="store_true", help="print one JSON document on stdout")
    p.add_argument("--selftest", action="store_true")
    p.add_argument("--serve", action="store_true", help="run the HTTP API (fastapi + uvicorn)")
    p.add_argument("--port", type=int, default=8000)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    def emit(payload: dict[str, Any], code: int) -> int:
        if args.json:
            print(json.dumps(payload, indent=2, default=str))
        elif "error" in payload:
            log(f"error: {payload['error']['message']}")
        return code

    set_model(None if args.no_model else args.model)
    if args.selftest:
        try:
            result = selftest()
        except AssertionError as exc:
            return emit({"error": {"code": "failed", "message": f"selftest: {exc}", "hint": None}}, EXIT_FAILED)
        if not args.json:
            log(json.dumps(result, indent=2))
        return emit({"selftest": result}, EXIT_OK)
    if args.serve:
        try:
            import uvicorn
        except ImportError:
            return emit(
                {
                    "error": {
                        "code": "failed_precondition",
                        "message": "fastapi/uvicorn not installed",
                        "hint": "pip install fastapi uvicorn python-multipart",
                    }
                },
                EXIT_USAGE,
            )
        uvicorn.run(create_app(), host="0.0.0.0", port=args.port)
        return EXIT_OK
    if not args.inputs or (args.output is None and not args.dry_run):
        parser.print_usage(sys.stderr)
        return emit(
            {
                "error": {
                    "code": "usage",
                    "message": "provide inputs and -o OUTPUT (or --dry-run / --selftest)",
                    "hint": "python phototiles.py photos/ -o restored/",
                }
            },
            EXIT_USAGE,
        )
    missing = [str(p) for p in args.inputs if not p.exists()]
    if missing:
        return emit({"error": {"code": "not_found", "message": f"input not found: {', '.join(missing)}", "hint": None}}, EXIT_NOT_FOUND)
    if args.batch_mb <= 0:
        return emit({"error": {"code": "usage", "message": "--batch-mb must be > 0", "hint": None}}, EXIT_USAGE)
    try:
        overrides = load_overrides(args.overrides)
    except (OSError, json.JSONDecodeError) as exc:
        return emit({"error": {"code": "invalid_argument", "message": f"overrides: {exc}", "hint": None}}, EXIT_USAGE)
    opts = EngineOptions(
        restore=not args.no_restore,
        orient=args.orient,
        gentle={"auto": None, "on": True, "off": False}[args.gentle],
        margin=args.margin,
        fmt=args.format,
        export_tiles=args.export_tiles,
        tiles=RestoreOptions(min_tile_size=args.min_tile_size, max_depth=args.max_depth, overlap=args.overlap, inpaint=args.inpaint),
        reference=args.reference,
    )
    summary = run_batches(
        args.inputs,
        args.output or Path("."),
        opts,
        batch_mb=args.batch_mb,
        pairing=args.pairing,
        swap=args.swap,
        overrides=overrides,
        per_sheet=args.pairs_per_sheet,
        make_zip=not args.no_zip,
        dry_run=args.dry_run,
    )
    if summary["images"] == 0:
        return emit(
            {"error": {"code": "not_found", "message": "no images found in inputs", "hint": f"extensions: {sorted(IMAGE_EXTS)}"}},
            EXIT_NOT_FOUND,
        )
    if not args.json:
        for entry in summary["batches"]:
            zips = ", ".join(f"{Path(z['path']).name} ({z['mb']} MB)" for z in entry.get("zips", []))
            log(f"{entry['batch']}: {len(entry['cards'])} cards, {entry['input_mb']} MB in{' -> ' + zips if zips else ''}")
        log(f"done: {summary.get('sides_processed', 0)} sides, {len(summary.get('failures', []))} failed")
    return emit(summary, EXIT_FAILED if summary.get("failures") else EXIT_OK)


if __name__ == "__main__":
    sys.exit(main())
