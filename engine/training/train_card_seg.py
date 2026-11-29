"""Reproduce engine/models/card-seg.onnx.

Fine-tunes Ultralytics YOLO11n-seg on antokun/pokemon-card-segmentation
(CC0, 107 phone photos with card-outline polygons). Trading cards share the
2.5x3.5 in outline, so the mask transfers to wrestling cards.

    pip install ultralytics onnx onnxslim
    python engine/training/train_card_seg.py --out engine/models/card-seg.onnx

Add your own photos to --extra (YOLO-seg layout: images/*.jpg + labels/*.txt)
to specialise the model on your backgrounds and sleeves.
"""

from __future__ import annotations

import argparse
import random
import shutil
import tarfile
import urllib.request
from pathlib import Path

DATASET_URL = "https://huggingface.co/datasets/antokun/pokemon-card-segmentation/resolve/main/343182_pokemon.tar"


def prepare(work: Path, extra: Path | None, val_count: int, seed: int) -> Path:
    import cv2

    archive = work / "dataset.tar"
    if not archive.exists():
        work.mkdir(parents=True, exist_ok=True)
        urllib.request.urlretrieve(DATASET_URL, archive)
    raw = work / "raw"
    if not raw.exists():
        with tarfile.open(archive) as tar:
            tar.extractall(raw, filter="data")
    images = sorted((raw / "images" / "train").glob("*.jpg"))
    labels_dir = raw / "labels" / "train"
    if extra:
        images += sorted((extra / "images").glob("*.jpg"))
    random.Random(seed).shuffle(images)
    val = set(images[:val_count])
    ds = work / "ds"
    for split in ("train", "val"):
        (ds / "images" / split).mkdir(parents=True, exist_ok=True)
        (ds / "labels" / split).mkdir(parents=True, exist_ok=True)
    for image_path in images:
        split = "val" if image_path in val else "train"
        label = (labels_dir if image_path.parent.parent == raw / "images" else extra / "labels") / f"{image_path.stem}.txt"  # type: ignore[operator]
        image = cv2.imread(str(image_path))
        scale = 1024 / max(image.shape[:2])
        if scale < 1:
            image = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        cv2.imwrite(str(ds / "images" / split / image_path.name), image, [cv2.IMWRITE_JPEG_QUALITY, 92])
        shutil.copy(label, ds / "labels" / split / label.name)
    config = ds / "data.yaml"
    config.write_text(f"path: {ds.resolve()}\ntrain: images/train\nval: images/val\nnames:\n  0: card\n")
    return config


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--work", type=Path, default=Path("/tmp/card-seg"))
    parser.add_argument("--out", type=Path, default=Path(__file__).resolve().parents[1] / "models" / "card-seg.onnx")
    parser.add_argument("--extra", type=Path, default=None)
    parser.add_argument("--epochs", type=int, default=60)
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--val-count", type=int, default=17)
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args()

    from ultralytics import YOLO

    data = prepare(args.work, args.extra, args.val_count, args.seed)
    model = YOLO("yolo11n-seg.pt")
    model.train(
        data=str(data),
        imgsz=640,
        epochs=args.epochs,
        batch=8,
        workers=2,
        device=args.device,
        patience=20,
        degrees=15,
        perspective=0.0005,
        fliplr=0.5,
        project=str(args.work / "runs"),
        name="card-seg",
        exist_ok=True,
    )
    best = args.work / "runs" / "card-seg" / "weights" / "best.pt"
    exported = Path(YOLO(str(best)).export(format="onnx", imgsz=640, opset=12, simplify=True))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(exported, args.out)
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
