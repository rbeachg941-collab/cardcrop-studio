from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import pytest

from cardengine.pipeline.detect_opencv import detect_cards_opencv
from cardengine.pipeline.enhance import enhance, estimate_noise
from cardengine.pipeline.geometry import order_quad, quad_from_mask, quad_iou, quad_metrics
from cardengine.pipeline.quality import assess, glare_fraction, sharpness
from cardengine.pipeline.rectify import Detection, detect_cards, rectify
from cardengine.pipeline.segment_yolo import YoloSegmenter

from .conftest import WRESTLER_CARD, card_face, fixture_quad, place_on_background

MODEL = Path(__file__).resolve().parents[1] / "models" / "card-seg.onnx"
TILTED = np.array([[310, 260], [820, 330], [770, 1080], [240, 1000]], np.float32)


def test_order_quad_is_clockwise_from_top_left():
    shuffled = np.array([[10, 100], [100, 0], [0, 0], [110, 90]], np.float32)
    assert order_quad(shuffled).tolist() == [[0, 0], [100, 0], [110, 90], [10, 100]]


def test_quad_from_mask_recovers_rounded_card_corners():
    mask = np.zeros((800, 600), np.uint8)
    r, x0, y0, x1, y1 = 18, 100, 100, 450, 590
    cv2.rectangle(mask, (x0 + r, y0), (x1 - r, y1), 255, -1)
    cv2.rectangle(mask, (x0, y0 + r), (x1, y1 - r), 255, -1)
    for cx, cy in ((x0 + r, y0 + r), (x1 - r, y0 + r), (x1 - r, y1 - r), (x0 + r, y1 - r)):
        cv2.circle(mask, (cx, cy), r, 255, -1)
    quad, rectangularity = quad_from_mask(mask)
    expected = np.array([[100, 100], [450, 100], [450, 590], [100, 590]], np.float32)
    assert np.max(np.abs(quad - expected)) < 3
    assert rectangularity > 0.98


def test_rectify_outputs_exact_5_by_7():
    image = place_on_background(card_face(WRESTLER_CARD), TILTED)
    flat = rectify(image, TILTED)
    h, w = flat.shape[:2]
    assert h * 5 == w * 7
    landscape = rectify(image, np.roll(TILTED, 1, axis=0)[[1, 2, 3, 0]])
    assert landscape.shape[0] * 7 == landscape.shape[1] * 5 or landscape.shape[0] * 5 == landscape.shape[1] * 7


def test_opencv_finds_tilted_card_on_textured_table():
    image = place_on_background(card_face(WRESTLER_CARD), TILTED)
    found = detect_cards_opencv(image)
    assert found, "no candidates"
    assert quad_iou(found[0].quad, TILTED) > 0.93


def test_opencv_finds_every_card_on_a_sheet():
    canvas = (1800, 1400)
    corners = [
        np.array([[100, 150], [550, 150], [550, 780], [100, 780]], np.float32),
        np.array([[680, 170], [1120, 140], [1150, 760], [705, 790]], np.float32),
        np.array([[1260, 160], [1700, 160], [1700, 780], [1260, 780]], np.float32),
    ]
    image = None
    for index, quad in enumerate(corners):
        face = card_face(WRESTLER_CARD, color=(40 + 60 * index, 90, 160))
        layer = place_on_background(face, quad, canvas, seed=5)
        if image is None:
            image = layer
        else:
            ch, cw = face.shape[:2]
            matrix = cv2.getPerspectiveTransform(np.array([[0, 0], [cw - 1, 0], [cw - 1, ch - 1], [0, ch - 1]], np.float32), quad)
            mask = cv2.warpPerspective(np.full((ch, cw), 255, np.uint8), matrix, canvas)
            image[mask > 0] = layer[mask > 0]
    found = detect_cards_opencv(image)
    assert len(found) == 3
    for quad in corners:
        assert max(quad_iou(quad, f.quad) for f in found) > 0.9


@pytest.mark.skipif(not MODEL.exists(), reason="card-seg.onnx not present")
@pytest.mark.parametrize("name", ["1038470_IMG20250418201014", "1038470_IMG20250419131706"])
def test_yolo_seg_outlines_real_photos(name):
    image, truth = fixture_quad(name)
    result = YoloSegmenter(MODEL).segment(image)
    assert len(result.candidates) == 1
    assert result.candidates[0].confidence > 0.8
    assert quad_iou(result.candidates[0].quad, truth) > 0.92


@pytest.mark.skipif(not MODEL.exists(), reason="card-seg.onnx not present")
def test_fused_detection_on_real_photo_uses_yolo():
    image, truth = fixture_quad("1038470_IMG20250418201014")
    detections, report = detect_cards(image, MODEL)
    assert report["yolo_available"] is True
    assert len(detections) == 1
    assert detections[0].method.startswith("yolo-seg") or detections[0].method.startswith("opencv+")
    assert quad_iou(detections[0].quad, truth) > 0.92


def test_detection_falls_back_to_full_frame_when_nothing_found():
    blank = np.full((600, 400, 3), 128, np.uint8)
    detections, _ = detect_cards(blank, Path("/nonexistent.onnx"))
    assert detections[0].fallback is True


def test_quality_flags_blur_and_glare():
    image = place_on_background(card_face(WRESTLER_CARD), TILTED)
    flat = rectify(image, TILTED)
    detection = Detection(TILTED, "opencv", 0.9, None)
    sharp_report = assess(flat, enhance(flat)[0], detection)
    blurred = cv2.GaussianBlur(flat, (0, 0), 6)
    blur_report = assess(blurred, blurred, detection)
    assert sharpness(cv2.cvtColor(blurred, cv2.COLOR_BGR2GRAY)) < sharpness(cv2.cvtColor(flat, cv2.COLOR_BGR2GRAY)) / 4
    assert {c.name: c.status for c in blur_report.checks}["sharpness"] != "pass"
    assert {c.name: c.status for c in sharp_report.checks}["sharpness"] == "pass"
    glared = flat.copy()
    cv2.circle(glared, (flat.shape[1] // 2, flat.shape[0] // 2), 160, (255, 255, 255), -1)
    assert glare_fraction(glared) > 0.06
    assert {c.name: c.status for c in assess(glared, glared, detection).checks}["glare"] == "fail"


def test_quality_fails_full_frame_fallback():
    flat = card_face(WRESTLER_CARD)
    h, w = flat.shape[:2]
    full = np.array([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]], np.float32)
    report = assess(flat, flat, Detection(full, "full-frame", 0.0, None, fallback=True))
    assert report.status == "fail"


def test_enhance_reduces_noise_and_keeps_size():
    rng = np.random.default_rng(1)
    flat = card_face(WRESTLER_CARD)
    noisy = np.clip(flat.astype(np.float32) + rng.normal(0, 14, flat.shape), 0, 255).astype(np.uint8)
    out, report = enhance(noisy)
    assert out.shape == noisy.shape
    assert any(step.startswith("denoise") for step in report.steps)
    assert estimate_noise(cv2.cvtColor(out, cv2.COLOR_BGR2GRAY)) < estimate_noise(cv2.cvtColor(noisy, cv2.COLOR_BGR2GRAY))


def test_quad_metrics_detect_keystone():
    square = np.array([[0, 0], [500, 0], [500, 700], [0, 700]], np.float32)
    keystoned = np.array([[100, 0], [400, 0], [500, 700], [0, 700]], np.float32)
    assert quad_metrics(square).keystone == pytest.approx(1.0)
    assert quad_metrics(keystoned).keystone > 1.5
