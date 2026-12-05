#!/usr/bin/env python3
"""Ricoh fi-8170 batch trading-card restoration & eBay 1600x1600 formatter.

Built specifically for Ricoh (Fujitsu) fi-8170 duplex sheet-fed card scans:
1. Strips the fi-8170 uniform black backing roller (low-variance dark edges)
   without clipping dark-bordered cards (Exquisite, Black Diamond, Metal).
2. Gently deskews sheet-feed tilt (0.15 to 4.0 degrees).
3. Removes vertical CIS glass dust streaks using BOTH:
   - Cross-batch sensor calibration (separately for *F front and *B back CIS
     strips, catching faint streaks pinned to the same X-column across cards).
   - Multi-scale per-card vertical streak detection (k=3, 6, 10 px, catching
     both raw fi-8170 lines and wider 2x Topaz-amplified streaks).
4. Highlight-safe LAB tone recovery (protects pastel/white card backs and
   faint serial numbers like 10/99 or gold/gray text).
5. Auto-upscales 2x only when max(h, w) < 1600 (skips already-upscaled Topaz
   files), sharpens typography, and exports full-bleed + eBay 1600x1600 sets.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Dict, List, Optional, Tuple
import zipfile

import cv2
import numpy as np


def trim_fi8170_roller_and_deskew(bgr: np.ndarray) -> np.ndarray:
    """Trim uniform fi-8170 black backing margins and deskew slight feed tilt."""
    h, w = bgr.shape[:2]
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)

    # Deskew slight sheet-feed tilt if card contour is distinct from black backing
    _, mask = cv2.threshold(gray, 42, 255, cv2.THRESH_BINARY)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (7, 7))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    out = bgr
    if contours:
        largest = max(contours, key=cv2.contourArea)
        if cv2.contourArea(largest) / float(h * w) >= 0.72:
            _, _, angle = cv2.minAreaRect(largest)
            if angle < -45:
                angle += 90
            elif angle > 45:
                angle -= 90
            if 0.15 <= abs(angle) <= 4.0:
                rot_m = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), angle, 1.0)
                out = cv2.warpAffine(
                    bgr,
                    rot_m,
                    (w, h),
                    flags=cv2.INTER_CUBIC,
                    borderMode=cv2.BORDER_REPLICATE,
                )

    # Strip ONLY uniform black backing strips (median < 44 AND std < 22) so dark
    # card borders (Exquisite / Black Diamond) are never clipped.
    g2 = cv2.cvtColor(out, cv2.COLOR_BGR2GRAY)
    oh, ow = g2.shape
    max_y = int(oh * 0.06)
    max_x = int(ow * 0.06)

    def is_roller_strip(line: np.ndarray) -> bool:
        return float(np.median(line)) < 44.0 and float(np.std(line)) < 22.0

    top = 0
    while top < max_y and is_roller_strip(g2[top, :]):
        top += 1
    bottom = oh - 1
    while bottom > oh - 1 - max_y and is_roller_strip(g2[bottom, :]):
        bottom -= 1
    left = 0
    while left < max_x and is_roller_strip(g2[:, left]):
        left += 1
    right = ow - 1
    while right > ow - 1 - max_x and is_roller_strip(g2[:, right]):
        right -= 1

    if right > left + int(ow * 0.86) and bottom > top + int(oh * 0.86):
        out = out[top : bottom + 1, left : right + 1]

    return out


def _detect_vertical_streak_cols(
    gray: np.ndarray,
    scales: Tuple[int, ...] = (3, 6, 10),
    min_consistency: float = 0.56,
    min_median_delta: float = 4.0,
) -> np.ndarray:
    """Multi-scale 1D column detector for raw and Topaz-widened CIS streaks."""
    h, w = gray.shape
    streak_cols = np.zeros(w, dtype=np.uint8)
    max_k = max(scales)
    margin = max(max_k + 2, int(w * 0.03))
    if w <= 2 * margin:
        return streak_cols

    for k in scales:
        left = gray[:, margin - k : w - margin - k]
        center = gray[:, margin : w - margin]
        right = gray[:, margin + k : w - margin + k]
        res = center - 0.5 * (left + right)

        med = np.median(res, axis=0)
        pos_frac = np.mean(res > 2.2, axis=0)
        neg_frac = np.mean(res < -2.2, axis=0)

        hits = (
            ((med >= min_median_delta) & (pos_frac >= min_consistency))
            | ((med <= -min_median_delta) & (neg_frac >= min_consistency))
        )
        streak_cols[margin : w - margin] = np.where(
            hits, 255, streak_cols[margin : w - margin]
        )

    return streak_cols


def calibrate_fi8170_sensor_columns(
    images: List[np.ndarray],
    target_width: int = 1000,
) -> np.ndarray:
    """Cross-batch CIS dust calibration across cards scanned on the same sensor.

    Dust on the fi-8170 front (*F) or back (*B) CIS strip stays at the same
    normalized X position across every card in a batch, while card artwork
    varies. Averaging column residuals across >=3 cards isolates faint streaks
    with near-zero false positives.
    """
    if len(images) < 3:
        return np.zeros(target_width, dtype=np.uint8)

    col_meds = []
    for bgr in images:
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        resized = cv2.resize(gray, (target_width, 600), interpolation=cv2.INTER_AREA)
        g = resized.astype(np.float32)
        res = np.zeros(target_width, dtype=np.float32)
        k = 4
        diff = g[:, k:-k] - 0.5 * (g[:, : -2 * k] + g[:, 2 * k :])
        res[k:-k] = np.median(diff, axis=0)
        col_meds.append(res)

    stack = np.vstack(col_meds)
    batch_med = np.median(stack, axis=0)
    same_sign_pos = np.mean(stack > 2.0, axis=0) >= 0.70
    same_sign_neg = np.mean(stack < -2.0, axis=0) >= 0.70

    mask_1d = np.zeros(target_width, dtype=np.uint8)
    margin = int(target_width * 0.03)
    hits = ((batch_med >= 3.2) & same_sign_pos) | ((batch_med <= -3.2) & same_sign_neg)
    hits[:margin] = False
    hits[-margin:] = False
    mask_1d[hits] = 255
    return mask_1d


def remove_fi8170_cis_streaks(
    bgr: np.ndarray,
    batch_sensor_mask: Optional[np.ndarray] = None,
) -> np.ndarray:
    """Remove Ricoh fi-8170 vertical CIS dust streaks via multi-scale inpainting."""
    h, w = bgr.shape[:2]
    if w < 40 or h < 40:
        return bgr

    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY).astype(np.float32)
    cols = _detect_vertical_streak_cols(gray)

    if batch_sensor_mask is not None and np.any(batch_sensor_mask):
        scaled = cv2.resize(
            batch_sensor_mask[None, :],
            (w, 1),
            interpolation=cv2.INTER_NEAREST,
        )[0]
        cols = np.maximum(cols, scaled)

    if not np.any(cols):
        return bgr

    mask = np.tile(cols[None, :], (h, 1))
    # Dilate horizontally by +-2 px to cover anti-aliased streak edges
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 1))
    mask = cv2.dilate(mask, kernel, iterations=1)
    return cv2.inpaint(bgr, mask, inpaintRadius=3, flags=cv2.INPAINT_TELEA)


def restore_tone_and_clarity(
    bgr: np.ndarray,
    allow_upscale: bool = True,
) -> np.ndarray:
    """Highlight-safe tone & clarity recovery for chrome, foil, and white backs."""
    # 1. Gentle edge-preserving denoise (keeps fine copyright print & autographs)
    clean = cv2.fastNlMeansDenoisingColored(bgr, None, 3, 3, 7, 21)

    # 2. LAB luminance recovery (branch on high-key white/pastel backs vs fronts)
    lab = cv2.cvtColor(clean, cv2.COLOR_BGR2LAB)
    l_chan, a_chan, b_chan = cv2.split(lab)
    l_f = l_chan.astype(np.float32)

    p90 = float(np.percentile(l_f, 90.0))
    lo = float(np.percentile(l_f, 0.5))

    if p90 > 210.0:
        # White/pastel card back (e.g. Crowd Reaction CR-3, Impeccable backs):
        # never blow out bright panels or faint gold/gray text.
        lo_eff = min(lo, 22.0)
        l_norm = np.clip((l_f - lo_eff) / max(1.0, 255.0 - lo_eff), 0.0, 1.0)
        l_base = np.clip(np.power(l_norm, 1.10) * 255.0, 0, 255).astype(np.uint8)
        clahe = cv2.createCLAHE(clipLimit=1.1, tileGridSize=(8, 8))
        l_final = cv2.addWeighted(l_base, 0.84, clahe.apply(l_base), 0.16, 0)
    else:
        # Chrome, foil, Black Diamond, Exquisite fronts/backs:
        # deepen milky CIS blacks without crushing dark foil/serials (e.g. 10/99).
        lo_eff = min(lo, 28.0)
        hi = max(float(np.percentile(l_f, 99.8)), 245.0)
        l_base = np.clip(
            (l_f - lo_eff) * (255.0 / max(1.0, hi - lo_eff)), 0, 255
        ).astype(np.uint8)
        clahe = cv2.createCLAHE(clipLimit=1.3, tileGridSize=(8, 8))
        l_final = cv2.addWeighted(l_base, 0.74, clahe.apply(l_base), 0.26, 0)

    restored = cv2.cvtColor(cv2.merge([l_final, a_chan, b_chan]), cv2.COLOR_LAB2BGR)

    # 3. Mild saturation lift
    hsv = cv2.cvtColor(restored, cv2.COLOR_BGR2HSV).astype(np.float32)
    hsv[:, :, 1] = np.clip(hsv[:, :, 1] * (1.03 if p90 > 210.0 else 1.06), 0, 255)
    restored = cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2BGR)

    # 4. Smart 2x Lanczos upscale (skip if already >=1600px, e.g. Topaz 2x outputs)
    h, w = restored.shape[:2]
    if allow_upscale and max(h, w) < 1600:
        restored = cv2.resize(restored, (w * 2, h * 2), interpolation=cv2.INTER_LANCZOS4)

    # 5. Crisp unsharp mask for typography
    blur = cv2.GaussianBlur(restored, (0, 0), sigmaX=1.1)
    return cv2.addWeighted(restored, 1.38, blur, -0.38, 0)


def fit_ebay_square(bgr: np.ndarray, size: int = 1600, pad: int = 70) -> np.ndarray:
    """Center restored card cleanly on a neutral eBay-compliant 1600x1600 canvas."""
    h, w = bgr.shape[:2]
    max_side = size - 2 * pad
    scale = min(max_side / float(w), max_side / float(h))
    nw, nh = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
    interp = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_LANCZOS4
    resized = cv2.resize(bgr, (nw, nh), interpolation=interp)

    canvas = np.full((size, size, 3), 247, dtype=np.uint8)
    x0 = (size - nw) // 2
    y0 = (size - nh) // 2
    canvas[y0 : y0 + nh, x0 : x0 + nw] = resized
    return canvas


def _sensor_side(path: Path) -> str:
    """Group fi-8170 duplex scans into front ('F') vs back ('B') sensor buckets."""
    stem = path.stem.upper()
    if "F-TOPAZ" in stem or stem.endswith("F"):
        return "F"
    if "B-TOPAZ" in stem or stem.endswith("B"):
        return "B"
    return "OTHER"


def process_folder(
    input_dir: Path,
    output_dir: Path,
    zip_path: Optional[Path] = None,
    allow_upscale: bool = True,
) -> List[Path]:
    full_dir = output_dir / "01_Restored_Full"
    ebay_dir = output_dir / "02_eBay_1600x1600"
    full_dir.mkdir(parents=True, exist_ok=True)
    ebay_dir.mkdir(parents=True, exist_ok=True)

    exts = {".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".bmp"}
    files = sorted(
        p for p in input_dir.iterdir() if p.is_file() and p.suffix.lower() in exts
    )

    # Pass 1: Load and trim roller margins, grouped by fi-8170 CIS side (F vs B)
    staged: List[Tuple[Path, str, np.ndarray]] = []
    by_side: Dict[str, List[np.ndarray]] = {"F": [], "B": [], "OTHER": []}
    for src in files:
        bgr = cv2.imread(str(src))
        if bgr is None:
            continue
        trimmed = trim_fi8170_roller_and_deskew(bgr)
        side = _sensor_side(src)
        staged.append((src, side, trimmed))
        by_side[side].append(trimmed)

    # Pass 2: Calibrate persistent CIS dust columns per sensor side
    sensor_masks = {
        side: calibrate_fi8170_sensor_columns(imgs)
        for side, imgs in by_side.items()
    }

    # Pass 3: De-streak, restore tone/clarity, and export
    outputs: List[Path] = []
    for src, side, trimmed in staged:
        destreaked = remove_fi8170_cis_streaks(trimmed, sensor_masks.get(side))
        restored = restore_tone_and_clarity(destreaked, allow_upscale=allow_upscale)
        ebay_sq = fit_ebay_square(restored, size=1600, pad=70)

        out_full = full_dir / f"{src.stem}_restored.jpg"
        out_ebay = ebay_dir / f"{src.stem}_ebay_1600x1600.jpg"
        cv2.imwrite(str(out_full), restored, [int(cv2.IMWRITE_JPEG_QUALITY), 94])
        cv2.imwrite(str(out_ebay), ebay_sq, [int(cv2.IMWRITE_JPEG_QUALITY), 93])
        outputs.extend([out_full, out_ebay])

    if zip_path is not None:
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for p in outputs:
                zf.write(p, arcname=str(p.relative_to(output_dir)))
            zf.write(Path(__file__), arcname="batch_card_restore.py")

    return outputs


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Batch restore Ricoh fi-8170 duplex trading-card scans for eBay."
    )
    parser.add_argument("input_dir", type=Path, help="Folder of fi-8170 card scans")
    parser.add_argument("output_dir", type=Path, help="Output folder")
    parser.add_argument("--zip", dest="zip_path", type=Path, default=None)
    parser.add_argument(
        "--no-upscale",
        action="store_true",
        help="Disable automatic 2x Lanczos upscaling",
    )
    args = parser.parse_args()

    out = process_folder(
        args.input_dir,
        args.output_dir,
        args.zip_path,
        allow_upscale=not args.no_upscale,
    )
    print(f"Restored {len(out) // 2} cards ({len(out)} output files).")


if __name__ == "__main__":
    main()
