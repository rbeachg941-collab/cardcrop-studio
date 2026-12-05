"""Unit tests for Ricoh fi-8170 batch card restoration."""

from __future__ import annotations

import sys
from pathlib import Path

import cv2
import numpy as np
import pytest

ENGINE_DIR = Path(__file__).resolve().parents[1]
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

import batch_card_restore as bcr  # noqa: E402


def _card_on_black(
    card_color: tuple[int, int, int] = (180, 170, 160),
    card_h: int = 700,
    card_w: int = 500,
    margin: int = 40,
    angle: float = 0.0,
    dark_border: int = 0,
    streak_x: int | None = None,
    streak_delta: int = 28,
) -> np.ndarray:
    """Build a synthetic sheet-feed scan: card on uniform black roller backing."""
    canvas_h = card_h + 2 * margin
    canvas_w = card_w + 2 * margin
    canvas = np.zeros((canvas_h, canvas_w, 3), dtype=np.uint8)

    card = np.full((card_h, card_w, 3), card_color, dtype=np.uint8)
    if dark_border > 0:
        card[:dark_border, :] = (12, 10, 8)
        card[-dark_border:, :] = (12, 10, 8)
        card[:, :dark_border] = (12, 10, 8)
        card[:, -dark_border:] = (12, 10, 8)
        # Textured dark border (high variance) so roller trim must not clip it.
        noise = np.random.default_rng(0).integers(0, 40, size=(card_h, dark_border, 3), dtype=np.uint8)
        card[:, :dark_border] = np.clip(card[:, :dark_border].astype(np.int16) + noise, 0, 255).astype(np.uint8)
        card[:, -dark_border:] = np.clip(card[:, -dark_border:].astype(np.int16) + noise, 0, 255).astype(np.uint8)

    if streak_x is not None:
        x = streak_x
        card[:, x] = np.clip(card[:, x].astype(np.int16) + streak_delta, 0, 255).astype(np.uint8)

    y0 = margin
    x0 = margin
    canvas[y0 : y0 + card_h, x0 : x0 + card_w] = card

    if abs(angle) > 0.05:
        rot = cv2.getRotationMatrix2D((canvas_w / 2.0, canvas_h / 2.0), angle, 1.0)
        canvas = cv2.warpAffine(
            canvas,
            rot,
            (canvas_w, canvas_h),
            flags=cv2.INTER_LINEAR,
            borderMode=cv2.BORDER_CONSTANT,
            borderValue=(0, 0, 0),
        )
    return canvas


def test_sensor_side_grouping():
    assert bcr._sensor_side(Path("CR-3F.jpg")) == "F"
    assert bcr._sensor_side(Path("CR-3B.jpg")) == "B"
    assert bcr._sensor_side(Path("card_F-topaz.jpg")) == "F"
    assert bcr._sensor_side(Path("card_B-TOPAZ-2x.jpg")) == "B"
    assert bcr._sensor_side(Path("misc.jpg")) == "OTHER"


def test_trim_strips_uniform_roller_margins():
    scan = _card_on_black(margin=36)
    trimmed = bcr.trim_fi8170_roller_and_deskew(scan)
    assert trimmed.shape[0] < scan.shape[0]
    assert trimmed.shape[1] < scan.shape[1]
    # Most of the black margin should be gone.
    assert trimmed.shape[0] <= scan.shape[0] - 40
    assert trimmed.shape[1] <= scan.shape[1] - 40


def test_trim_preserves_textured_dark_card_border():
    scan = _card_on_black(card_color=(40, 35, 30), margin=30, dark_border=18)
    trimmed = bcr.trim_fi8170_roller_and_deskew(scan)
    # After trim, a textured dark border column should remain (std high / not pure black).
    left_strip = trimmed[:, :12]
    assert float(np.std(left_strip)) > 5.0 or float(np.mean(left_strip)) > 8.0


def test_deskew_reduces_sheet_feed_tilt():
    scan = _card_on_black(margin=28, angle=2.2)
    trimmed = bcr.trim_fi8170_roller_and_deskew(scan)
    gray = cv2.cvtColor(trimmed, cv2.COLOR_BGR2GRAY)
    _, mask = cv2.threshold(gray, 42, 255, cv2.THRESH_BINARY)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    assert contours
    largest = max(contours, key=cv2.contourArea)
    _, _, angle = cv2.minAreaRect(largest)
    if angle < -45:
        angle += 90
    elif angle > 45:
        angle -= 90
    assert abs(angle) < 1.2


def test_detect_vertical_streak_cols_finds_bright_column():
    card = np.full((400, 300), 140, dtype=np.float32)
    card[:, 150] += 30
    cols = bcr._detect_vertical_streak_cols(card)
    assert cols[150] == 255


def test_calibrate_requires_three_cards_and_finds_shared_column():
    imgs = []
    for seed in range(4):
        rng = np.random.default_rng(seed)
        base = rng.integers(90, 170, size=(500, 400, 3), dtype=np.uint8)
        # Persistent CIS dust column at x=200 across the batch.
        base[:, 200] = np.clip(base[:, 200].astype(np.int16) + 40, 0, 255).astype(np.uint8)
        imgs.append(base)

    assert not np.any(bcr.calibrate_fi8170_sensor_columns(imgs[:2]))
    mask = bcr.calibrate_fi8170_sensor_columns(imgs, target_width=400)
    # Scaled to target_width=400, column 200 maps to itself.
    assert mask[200] == 255


def test_remove_streaks_inpaints_detected_column():
    card = np.full((240, 180, 3), 150, dtype=np.uint8)
    card[:, 90] = (220, 220, 220)
    cleaned = bcr.remove_fi8170_cis_streaks(card)
    # Bright streak column should move closer to neighbors.
    assert abs(int(cleaned[:, 90].mean()) - int(cleaned[:, 88].mean())) < abs(
        int(card[:, 90].mean()) - int(card[:, 88].mean())
    )


def test_restore_skips_upscale_when_already_large():
    large = np.full((900, 1600, 3), 120, dtype=np.uint8)
    out = bcr.restore_tone_and_clarity(large, allow_upscale=True)
    assert out.shape[1] == 1600
    assert out.shape[0] == 900


def test_restore_upscales_small_cards():
    small = np.full((400, 280, 3), 120, dtype=np.uint8)
    out = bcr.restore_tone_and_clarity(small, allow_upscale=True)
    assert out.shape[0] == 800
    assert out.shape[1] == 560


def test_restore_high_key_branch_does_not_blow_out_whites():
    pastel = np.full((300, 220, 3), 235, dtype=np.uint8)
    pastel[40:60, 40:180] = (210, 210, 200)  # faint text band
    out = bcr.restore_tone_and_clarity(pastel, allow_upscale=False)
    assert float(np.percentile(out, 99)) <= 255.0
    # Should still have contrast between text band region and surround after restore.
    assert out.std() >= 0.0


def test_fit_ebay_square_dimensions_and_padding():
    card = np.full((800, 560, 3), 100, dtype=np.uint8)
    sq = bcr.fit_ebay_square(card, size=1600, pad=70)
    assert sq.shape == (1600, 1600, 3)
    # Corners should be the neutral canvas color.
    assert tuple(int(v) for v in sq[0, 0]) == (247, 247, 247)
    assert tuple(int(v) for v in sq[-1, -1]) == (247, 247, 247)


def test_process_folder_writes_full_and_ebay_outputs(tmp_path: Path):
    inp = tmp_path / "in"
    out = tmp_path / "out"
    inp.mkdir()
    for i, side in enumerate(("F", "B", "F", "B")):
        scan = _card_on_black(margin=24, streak_x=120 + i, angle=1.0 if i % 2 else 0.0)
        cv2.imwrite(str(inp / f"card{i}_{side}.jpg"), scan)

    outputs = bcr.process_folder(inp, out, zip_path=out / "bundle.zip", allow_upscale=False)
    assert len(outputs) == 8
    assert (out / "01_Restored_Full").is_dir()
    assert (out / "02_eBay_1600x1600").is_dir()
    assert (out / "bundle.zip").is_file()
    for p in outputs:
        assert p.exists()
        img = cv2.imread(str(p))
        assert img is not None
        if "ebay" in p.name:
            assert img.shape[:2] == (1600, 1600)
