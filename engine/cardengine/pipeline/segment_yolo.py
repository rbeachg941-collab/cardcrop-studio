from __future__ import annotations

import ast
import threading
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from .detect_opencv import Candidate
from .geometry import aspect_score, quad_from_mask


@dataclass
class SegResult:
    candidates: list[Candidate]
    masks: list[np.ndarray]


class YoloSegmenter:
    """Ultralytics YOLO-seg ONNX export: output0 [1, 4+nc+32, N], output1 [1, 32, mh, mw]."""

    def __init__(self, model_path: Path, conf: float = 0.35, iou: float = 0.5) -> None:
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self.session = ort.InferenceSession(str(model_path), options, providers=["CPUExecutionProvider"])
        meta = self.session.get_modelmeta().custom_metadata_map
        if meta.get("task", "segment") != "segment":
            raise ValueError(f"{model_path.name} is a '{meta.get('task')}' model, expected 'segment'")
        self.names = ast.literal_eval(meta["names"]) if "names" in meta else {0: "card"}
        shape = self.session.get_inputs()[0].shape
        self.size = int(shape[2]) if isinstance(shape[2], int) else 640
        self.input_name = self.session.get_inputs()[0].name
        self.conf = conf
        self.iou = iou
        self._lock = threading.Lock()

    def _letterbox(self, image: np.ndarray) -> tuple[np.ndarray, float, tuple[int, int]]:
        h, w = image.shape[:2]
        scale = min(self.size / h, self.size / w)
        nh, nw = round(h * scale), round(w * scale)
        resized = cv2.resize(image, (nw, nh), interpolation=cv2.INTER_LINEAR)
        top, left = (self.size - nh) // 2, (self.size - nw) // 2
        canvas = np.full((self.size, self.size, 3), 114, dtype=np.uint8)
        canvas[top : top + nh, left : left + nw] = resized
        return canvas, scale, (left, top)

    def segment(self, image: np.ndarray) -> SegResult:
        h, w = image.shape[:2]
        boxed, scale, (pad_x, pad_y) = self._letterbox(image)
        blob = cv2.cvtColor(boxed, cv2.COLOR_BGR2RGB).astype(np.float32).transpose(2, 0, 1)[None] / 255.0
        with self._lock:
            preds, protos = self.session.run(None, {self.input_name: blob})
        preds = preds[0].T
        protos = protos[0]
        nc = preds.shape[1] - 4 - protos.shape[0]
        scores = preds[:, 4 : 4 + nc].max(axis=1)
        keep = scores >= self.conf
        if not np.any(keep):
            return SegResult([], [])
        preds, scores = preds[keep], scores[keep]
        cx, cy, bw, bh = preds[:, 0], preds[:, 1], preds[:, 2], preds[:, 3]
        boxes = np.stack([cx - bw / 2, cy - bh / 2, bw, bh], axis=1)
        indices = cv2.dnn.NMSBoxes(boxes.tolist(), scores.tolist(), self.conf, self.iou)
        indices = np.array(indices).reshape(-1)
        mh, mw = protos.shape[1:]
        proto_flat = protos.reshape(protos.shape[0], -1)
        candidates: list[Candidate] = []
        masks: list[np.ndarray] = []
        for index in indices:
            coefficients = preds[index, 4 + nc :]
            mask = 1 / (1 + np.exp(-(coefficients @ proto_flat)))
            mask = mask.reshape(mh, mw)
            x0, y0, bw_i, bh_i = boxes[index]
            sx, sy = mw / self.size, mh / self.size
            crop = np.zeros_like(mask)
            cx0, cy0 = int(max(0, np.floor(x0 * sx))), int(max(0, np.floor(y0 * sy)))
            cx1, cy1 = int(min(mw, np.ceil((x0 + bw_i) * sx))), int(min(mh, np.ceil((y0 + bh_i) * sy)))
            crop[cy0:cy1, cx0:cx1] = mask[cy0:cy1, cx0:cx1]
            full = cv2.resize(crop, (self.size, self.size), interpolation=cv2.INTER_LINEAR)
            unpadded = full[pad_y : pad_y + round(h * scale), pad_x : pad_x + round(w * scale)]
            native = cv2.resize(unpadded, (w, h), interpolation=cv2.INTER_LINEAR) > 0.5
            fitted = quad_from_mask(native.astype(np.uint8) * 255)
            if fitted is None:
                continue
            quad, rectangularity = fitted
            confidence = float(scores[index])
            aspect = aspect_score(quad)
            candidates.append(
                Candidate(
                    quad=quad,
                    score=0.6 * confidence + 0.25 * rectangularity + 0.15 * aspect,
                    method="yolo-seg",
                    confidence=confidence,
                    detail={"rectangularity": rectangularity, "aspect": aspect, "mask_pixels": float(native.sum())},
                )
            )
            masks.append(native)
        return SegResult(candidates, masks)


_segmenter: YoloSegmenter | None = None
_segmenter_error: str | None = None
_segmenter_lock = threading.Lock()


def get_segmenter(model_path: Path) -> YoloSegmenter | None:
    global _segmenter, _segmenter_error
    with _segmenter_lock:
        if _segmenter is None and _segmenter_error is None:
            if not model_path.exists():
                _segmenter_error = f"model not found: {model_path}"
            else:
                try:
                    _segmenter = YoloSegmenter(model_path)
                except Exception as error:  # noqa: BLE001 - surfaced through /health
                    _segmenter_error = str(error)
        return _segmenter


def segmenter_status() -> dict[str, str | None]:
    return {"loaded": "yes" if _segmenter else "no", "error": _segmenter_error}
