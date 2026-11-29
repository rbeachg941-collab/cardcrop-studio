from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np


@dataclass
class EnhanceReport:
    steps: list[str]
    noise_sigma: float
    upscaled: bool

    def to_json(self) -> dict[str, Any]:
        return {"steps": self.steps, "noise_sigma": round(self.noise_sigma, 3), "upscaled": self.upscaled}


def estimate_noise(gray: np.ndarray) -> float:
    """Immerkaer's fast noise estimate (sigma in 8-bit units)."""
    kernel = np.array([[1, -2, 1], [-2, 4, -2], [1, -2, 1]], dtype=np.float64)
    h, w = gray.shape
    conv = cv2.filter2D(gray.astype(np.float64), -1, kernel)
    return float(np.sum(np.abs(conv)) * np.sqrt(0.5 * np.pi) / (6 * (w - 2) * (h - 2)))


def color_balance(image: np.ndarray, clip: float = 0.5, strength: float = 0.6) -> np.ndarray:
    """Per-channel percentile stretch blended with the original to keep foil colour."""
    out = np.empty_like(image, dtype=np.float32)
    for channel in range(3):
        values = image[:, :, channel]
        low, high = np.percentile(values, [clip, 100 - clip])
        if high - low < 10:
            out[:, :, channel] = values
            continue
        out[:, :, channel] = (values.astype(np.float32) - low) * (255.0 / (high - low))
    blended = cv2.addWeighted(image.astype(np.float32), 1 - strength, np.clip(out, 0, 255), strength, 0)
    return np.clip(blended, 0, 255).astype(np.uint8)


def local_contrast(image: np.ndarray, clip_limit: float = 1.6, strength: float = 0.5) -> np.ndarray:
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    l_channel = lab[:, :, 0]
    tiles = max(4, min(12, image.shape[0] // 150))
    equalized = cv2.createCLAHE(clipLimit=clip_limit, tileGridSize=(tiles, tiles)).apply(l_channel)
    lab[:, :, 0] = cv2.addWeighted(l_channel, 1 - strength, equalized, strength, 0)
    return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)


def unsharp(image: np.ndarray, sigma: float = 1.2, amount: float = 0.6) -> np.ndarray:
    blurred = cv2.GaussianBlur(image, (0, 0), sigma)
    return cv2.addWeighted(image, 1 + amount, blurred, -amount, 0)


class RealEsrgan:
    """Tiled Real-ESRGAN x4 (realesr-general-x4v3) via ONNX Runtime."""

    def __init__(self, model_path: Path, tile: int = 192, pad: int = 12) -> None:
        import onnxruntime as ort

        self.session = ort.InferenceSession(str(model_path), providers=["CPUExecutionProvider"])
        self.input_name = self.session.get_inputs()[0].name
        self.tile = tile
        self.pad = pad
        self.scale = 4
        self._lock = threading.Lock()

    def upscale(self, image: np.ndarray) -> np.ndarray:
        h, w = image.shape[:2]
        rgb = cv2.cvtColor(image, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
        out = np.zeros((h * self.scale, w * self.scale, 3), dtype=np.float32)
        for y in range(0, h, self.tile):
            for x in range(0, w, self.tile):
                y0, x0 = max(0, y - self.pad), max(0, x - self.pad)
                y1, x1 = min(h, y + self.tile + self.pad), min(w, x + self.tile + self.pad)
                patch = rgb[y0:y1, x0:x1].transpose(2, 0, 1)[None]
                with self._lock:
                    result = self.session.run(None, {self.input_name: patch})[0][0].transpose(1, 2, 0)
                ty0, tx0 = (y - y0) * self.scale, (x - x0) * self.scale
                th = (min(h, y + self.tile) - y) * self.scale
                tw = (min(w, x + self.tile) - x) * self.scale
                out[y * self.scale : y * self.scale + th, x * self.scale : x * self.scale + tw] = result[ty0 : ty0 + th, tx0 : tx0 + tw]
        return cv2.cvtColor((np.clip(out, 0, 1) * 255).round().astype(np.uint8), cv2.COLOR_RGB2BGR)


_esrgan: RealEsrgan | None = None
_esrgan_lock = threading.Lock()


def _get_esrgan(model_path: Path) -> RealEsrgan | None:
    global _esrgan
    with _esrgan_lock:
        if _esrgan is None and model_path.exists():
            _esrgan = RealEsrgan(model_path)
        return _esrgan


def enhance(image: np.ndarray, upscale_model: Path | None = None, upscale_min_side: int = 0) -> tuple[np.ndarray, EnhanceReport]:
    steps: list[str] = []
    out = image
    upscaled = False
    if upscale_model is not None and upscale_min_side > 0 and min(out.shape[:2]) < upscale_min_side:
        model = _get_esrgan(upscale_model)
        if model is not None:
            out = model.upscale(out)
            target_long = max(image.shape[:2]) * 2
            scale = target_long / max(out.shape[:2])
            if scale < 1:
                out = cv2.resize(out, (round(out.shape[1] * scale), round(out.shape[0] * scale)), interpolation=cv2.INTER_AREA)
            steps.append("real-esrgan-x4")
            upscaled = True
    noise = estimate_noise(cv2.cvtColor(out, cv2.COLOR_BGR2GRAY))
    if noise > 4.0 and not upscaled:
        strength = float(min(7.0, noise * 0.8))
        out = cv2.fastNlMeansDenoisingColored(out, None, strength, strength, 5, 15)
        steps.append(f"denoise:{strength:.1f}")
    out = color_balance(out)
    steps.append("color-balance")
    out = local_contrast(out)
    steps.append("clahe")
    out = unsharp(out, amount=0.35 if upscaled else 0.6)
    steps.append("unsharp")
    return out, EnhanceReport(steps, noise, upscaled)
