from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import pytest

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def engine_env(tmp_path, monkeypatch):
    from cardengine import config, db, storage
    from cardengine.ebay import client

    monkeypatch.setenv("ENGINE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ENGINE_WORKERS", "0")
    monkeypatch.delenv("ENGINE_DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("ENGINE_API_KEY", raising=False)
    for name in ("EBAY_CLIENT_ID", "EBAY_CLIENT_SECRET", "EBAY_RU_NAME", "EBAY_MARKETPLACE_INSIGHTS"):
        monkeypatch.delenv(name, raising=False)
    config.reload_settings()
    db.reset_engine()
    storage.reset_backend()
    client.reset_client()
    yield
    db.reset_engine()
    storage.reset_backend()
    client.reset_client()


def card_face(lines: list[tuple[str, float, int]], size=(500, 700), color=(40, 70, 170), border=(235, 235, 235)) -> np.ndarray:
    """Render a flat card: white border, coloured panel, and text lines (text, scale, y)."""
    w, h = size
    card = np.full((h, w, 3), border, np.uint8)
    cv2.rectangle(card, (24, 24), (w - 25, h - 25), color, -1)
    cv2.circle(card, (w // 2, h // 2 - 40), 120, (60, 160, 220), -1)
    for text, scale, y in lines:
        thickness = max(2, int(scale * 2.2))
        (tw, _), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_DUPLEX, scale, thickness)
        x = max(30, (w - tw) // 2)
        cv2.rectangle(card, (x - 8, y - int(34 * scale)), (x + tw + 8, y + int(12 * scale)), (250, 250, 250), -1)
        cv2.putText(card, text, (x, y), cv2.FONT_HERSHEY_DUPLEX, scale, (20, 20, 20), thickness, cv2.LINE_AA)
    return card


def place_on_background(card: np.ndarray, corners: np.ndarray, canvas=(1200, 1500), seed: int = 3) -> np.ndarray:
    """Warp a flat card onto a textured tabletop at the given corner positions."""
    rng = np.random.default_rng(seed)
    w, h = canvas
    base = rng.normal(0, 1, (h // 20, w // 20, 3)).astype(np.float32)
    texture = cv2.resize(base, (w, h), interpolation=cv2.INTER_CUBIC)
    background = np.clip(90 + 18 * texture + rng.normal(0, 3, (h, w, 3)), 0, 255).astype(np.uint8)
    background[:, :, 0] = np.clip(background[:, :, 0].astype(int) - 25, 0, 255)
    ch, cw = card.shape[:2]
    src = np.array([[0, 0], [cw - 1, 0], [cw - 1, ch - 1], [0, ch - 1]], np.float32)
    matrix = cv2.getPerspectiveTransform(src, corners.astype(np.float32))
    warped = cv2.warpPerspective(card, matrix, (w, h))
    mask = cv2.warpPerspective(np.full((ch, cw), 255, np.uint8), matrix, (w, h))
    out = background.copy()
    out[mask > 0] = warped[mask > 0]
    return out


def encode_jpeg(image: np.ndarray, quality: int = 92) -> bytes:
    ok, data = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, quality])
    assert ok
    return data.tobytes()


def fixture_quad(name: str) -> tuple[np.ndarray, np.ndarray]:
    from cardengine.pipeline.geometry import order_quad

    image = cv2.imread(str(FIXTURES / f"{name}.jpg"))
    h, w = image.shape[:2]
    values = list(map(float, (FIXTURES / f"{name}.txt").read_text().split()[1:]))
    pts = np.array(values).reshape(-1, 2) * [w, h]
    quad = order_quad(pts) if len(pts) == 4 else order_quad(cv2.boxPoints(cv2.minAreaRect(pts.astype(np.float32))))
    return image, quad


WRESTLER_CARD = [
    ("2023 PANINI", 1.0, 80),
    ("PRIZM WWE", 1.0, 130),
    ("ROMAN REIGNS", 1.5, 560),
    ("NO. 12  RC", 0.9, 620),
]
