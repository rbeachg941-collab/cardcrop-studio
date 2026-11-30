from __future__ import annotations

import json
import zipfile
from pathlib import Path

import cv2
import numpy as np
import pytest

import phototiles as pt


@pytest.fixture(autouse=True)
def opencv_only():
    pt.set_model(None)
    yield
    pt.set_model(pt.DEFAULT_MODEL)


def _write_scene(path: Path, landscape: bool = False) -> None:
    scene, _ = pt._synthetic_scene(landscape=landscape)
    cv2.imwrite(str(path), scene)


def test_selftest_passes():
    result = pt.selftest()
    assert result["tile_roundtrip"] is True
    assert result["crop_corner_error_px_portrait"] < 12
    assert result["spectral_softmax_identities"] is True


@pytest.mark.parametrize("landscape", [False, True])
def test_smart_crop_finds_card(landscape):
    scene, truth = pt._synthetic_scene(landscape=landscape)
    chosen, _, scale = pt.detect_card(scene)
    assert chosen is not None
    assert np.max(np.linalg.norm(pt.order_quad(chosen.quad / scale) - truth, axis=1)) < 12
    card, report = pt.smart_crop(scene)
    h, w = card.shape[:2]
    assert report["exact_ratio"] is True
    assert max(h, w) / min(h, w) == pytest.approx(pt.CARD_RATIO, abs=0.03)
    assert (w > h) == landscape


def test_fullframe_override_skips_detection():
    scene, _ = pt._synthetic_scene()
    card, report = pt.smart_crop(scene, {"type": "fullframe"})
    assert report["method"] == "full-frame"
    assert card.shape == scene.shape


def test_pairing_by_name_and_sequence(tmp_path):
    names = ["a_front.jpg", "a_back.jpg", "b-f.jpg", "b-b.jpg", "solo.jpg"]
    paths = [tmp_path / n for n in names]
    for p in paths:
        p.write_bytes(b"x")
    pairs = {pair.card_id: pair for pair in pt.pair_files(paths)}
    assert pairs["a"].front.name == "a_front.jpg" and pairs["a"].back.name == "a_back.jpg"
    assert pairs["b"].back.name == "b-b.jpg"
    assert pairs["solo"].back is None

    seq = [tmp_path / f"IMG_{i}.jpg" for i in range(4)]
    for p in seq:
        p.write_bytes(b"x")
    swapped = pt.pair_files(seq, pairing="sequential", swap=True)
    assert [(p.front.name, p.back.name) for p in swapped] == [("IMG_1.jpg", "IMG_0.jpg"), ("IMG_3.jpg", "IMG_2.jpg")]


def test_batches_never_split_a_pair(tmp_path):
    paths = []
    for i in range(5):
        for side in ("front", "back"):
            p = tmp_path / f"c{i}_{side}.jpg"
            p.write_bytes(b"\0" * 400_000)
            paths.append(p)
    batches = pt.plan_batches(pt.pair_files(paths), limit_bytes=1_000_000)
    assert [len(b) for b in batches] == [1, 1, 1, 1, 1]
    for batch in batches:
        assert all(pair.back is not None for pair in batch)
    assert len(pt.plan_batches(pt.pair_files(paths), limit_bytes=2_000_000)) == 3


def test_capped_zip_rolls_over_parts(tmp_path):
    files = []
    rng = np.random.default_rng(0)
    for i in range(3):
        f = tmp_path / f"card{i}.bin"
        f.write_bytes(rng.bytes(600_000))
        files.append(f)
    archive = pt.CappedZip(tmp_path / "batch_001", limit_bytes=1_000_000)
    for f in files:
        archive.add_group([(f, f.name)])
    parts = archive.close()
    assert len(parts) == 3
    for part in parts:
        assert part.stat().st_size <= 1_000_000
        assert len(zipfile.ZipFile(part).namelist()) == 1


def test_overrides_both_layouts(tmp_path):
    v7 = tmp_path / "v7.json"
    v7.write_text(json.dumps({"overrides": {"x.jpg": {"rotate": "CW"}}}))
    v6 = tmp_path / "v6.json"
    v6.write_text(json.dumps({"bboxes": {"x.jpg": [10, 20, 900, 980]}, "angles": {"x": "CCW"}, "fullframe": ["y.jpg"]}))
    assert pt.override_for(Path("x.jpg"), pt.load_overrides(v7))["rotate"] == "CW"
    v6_overrides = pt.load_overrides(v6)
    assert pt.override_for(Path("dir/x.jpg"), v6_overrides)["crop"] == [10, 20, 900, 980]
    assert pt.override_for(Path("y.jpg"), v6_overrides)["type"] == "fullframe"


def test_cli_dry_run_json(tmp_path, capsys):
    _write_scene(tmp_path / "card_front.jpg")
    _write_scene(tmp_path / "card_back.jpg", landscape=True)
    assert pt.main([str(tmp_path), "--dry-run", "--json", "--no-model"]) == pt.EXIT_OK
    doc = json.loads(capsys.readouterr().out)
    assert doc["dry_run"] is True and doc["cards"] == 1
    assert doc["batches"][0]["cards"][0] == {"card_id": "card", "front": "card_front.jpg", "back": "card_back.jpg"}


def test_cli_errors_are_json(tmp_path, capsys):
    assert pt.main(["--json"]) == pt.EXIT_USAGE
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "usage"
    assert pt.main([str(tmp_path / "missing"), "-o", str(tmp_path / "out"), "--json"]) == pt.EXIT_NOT_FOUND
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "not_found"


def test_end_to_end_batch(tmp_path, capsys):
    src = tmp_path / "in"
    src.mkdir()
    _write_scene(src / "card_front.jpg")
    _write_scene(src / "card_back.jpg")
    out = tmp_path / "out"
    code = pt.main([str(src), "-o", str(out), "--json", "--no-model", "--orient", "keep"])
    assert code == pt.EXIT_OK
    summary = json.loads(capsys.readouterr().out)
    assert summary["sides_processed"] == 2 and summary["failures"] == []
    card_dir = out / "batch_001" / "card"
    for side in ("front", "back"):
        image = cv2.imread(str(card_dir / f"card_{side}.png"))
        assert image.shape[:2] == (pt.FINAL_LONG, pt.FINAL_SHORT)
    assert (out / "batch_001.zip").is_file()
    assert (out / "batch_001" / "report.jsonl").read_text().count("\n") == 1
