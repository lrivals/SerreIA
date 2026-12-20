"""Greenhouse labeling loop end to end (docs/18 V11): synthetic captures archived by a stub
model -> active learning selection -> simulated Label Studio export -> data/serre/ ->
data/yolo/ (build_yolo_dataset --extra-labels) and the classifier index. No GPU, no network,
no Label Studio, no weights."""

import json
import shutil
import zlib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import cv2
import numpy as np
import pandas as pd
import pytest
import yaml
from PIL import Image

from common.mqtt import VisionResult
from edge.archive import Archive
from vision.datasets import build_index as bi
from vision.labeling import build_yolo_dataset as byd
from vision.labeling import journal as jr
from vision.labeling import serre_loop as sl
from vision.labeling.label_studio import CLASSE_NAME, label_config, task_regions
from vision.labeling.yolo_format import label_path, read_labels

T0 = datetime(2026, 12, 14, 6, 0, tzinfo=UTC)
W, H = 160, 120
MILDIOU = "tomate/maladie/mildiou"
LEAVES = [(20, 20, 60, 70), (90, 40, 140, 100)]  # pixels, x0 y0 x1 y1


def capture(seed: int) -> np.ndarray:
    """RGB 'greenhouse capture': soil background, two leaves, one brown spot."""
    rng = np.random.default_rng(seed)
    img = np.full((H, W, 3), (110, 80, 50), np.uint8)
    img = np.clip(img + rng.integers(-15, 15, img.shape), 0, 255).astype(np.uint8)
    for x0, y0, x1, y1 in LEAVES:
        cv2.ellipse(img, ((x0 + x1) // 2, (y0 + y1) // 2), ((x1 - x0) // 2, (y1 - y0) // 2),
                    0, 0, 360, (40, 150 + seed % 60, 40), -1)  # fmt: skip
    cv2.circle(img, (40, 45), 6, (120, 90, 30), -1)
    return img


def stub_model(img: np.ndarray, seed: int) -> list[dict]:
    """Stand-in for the two-stage pipeline: the known leaves, a sante confidence that depends
    on the image (some captures are uncertain), as in edge/vision/pipeline.py records."""
    conf = 0.35 + (zlib.crc32(img.tobytes()) % 1000) / 1000 * 0.6
    return [
        {"bbox": (x0 / W, y0 / H, (x1 - x0) / W, (y1 - y0) / H), "espece": "tomate",
         "espece_conf": 0.95, "sante": "anormal", "sante_conf": conf, "classe": MILDIOU,
         "classe_conf": 0.8}
        for x0, y0, x1, y1 in LEAVES
    ]  # fmt: skip


def make_archive(root: Path, n_per_cam: int = 12) -> Archive:
    archive = Archive(root / "archive")
    for c, cam in enumerate(("cam-z1-a", "cam-z2-a")):
        for i in range(n_per_cam):
            seed = 100 * c + i
            img = capture(seed)
            dets = stub_model(img, seed)
            res = VisionResult(ts=T0 + timedelta(hours=7 * i), camera=cam,
                               image_id=f"{cam}-{i:03d}", modele="stub-v0", detections=dets,
                               score_anomalie=0.0, surface_verte_px=0)  # fmt: skip
            rows = [{k: d[k] for k in ("espece_conf", "sante_conf", "classe_conf")}
                    | {"entropie": 0.2} for d in dets]  # fmt: skip
            archive.save(img, res, {"classifieur": rows, "taille_image": [H, W]})
    return archive


def annotate(task: dict, i: int) -> dict:
    """What an annotator does in Label Studio, in its JSON export format: accept the
    pre-annotation, set a classe on the first box, add a `plante` box, or cancel."""
    task = json.loads(json.dumps(task))
    task["id"] = i + 1
    result = []
    for j, r in enumerate(task["predictions"][0]["result"]):
        region = {k: r[k] for k in ("id", "type", "from_name", "to_name", "original_width",
                                    "original_height", "image_rotation", "value")}  # fmt: skip
        region["origin"] = "prediction"
        result.append(region)
        if j == 0:
            choice = {**region, "type": "choices", "from_name": CLASSE_NAME, "origin": "manual"}
            choice["value"] = {**{k: r["value"][k] for k in ("x", "y", "width", "height")},
                               "rotation": 0, "choices": [MILDIOU]}  # fmt: skip
            result.append(choice)
    if i % 3 == 1:  # a whole plant the detector missed
        result.append({"id": f"m{i}", "type": "rectanglelabels", "from_name": "label",
                       "to_name": "image", "original_width": W, "original_height": H,
                       "value": {"x": 5, "y": 5, "width": 90, "height": 90, "rotation": 0,
                                 "rectanglelabels": ["plante"]}})  # fmt: skip
    task["annotations"] = [{"id": 100 + i, "completed_by": 1, "was_cancelled": i == 2,
                            "result": [] if i == 2 else result, "lead_time": 12.5}]  # fmt: skip
    return task


@pytest.fixture
def data_dir(tmp_path):
    """data/ with a tiny PlantDoc (6 TRAIN, 2 TEST, one VOC box each)."""
    d = tmp_path / "data"
    for split, n in (("train", 6), ("test", 2)):
        (d / "plantdoc" / split).mkdir(parents=True)
        for i in range(n):
            stem = f"{split}{i}"
            rng = np.random.default_rng(zlib.crc32(stem.encode()))
            Image.fromarray(rng.integers(0, 255, (48, 64, 3), dtype=np.uint8)).save(
                d / "plantdoc" / split / f"{stem}.jpg"
            )
            (d / "plantdoc" / split / f"{stem}.xml").write_text(
                "<annotation><size><width>64</width><height>48</height></size><object><name>"
                "Tomato leaf</name><bndbox><xmin>4</xmin><ymin>4</ymin><xmax>30</xmax>"
                "<ymax>30</ymax></bndbox></object></annotation>"
            )
    return d


def test_label_config_and_regions():
    xml = label_config(classes_clf=[MILDIOU])
    assert f'<Choices name="{CLASSE_NAME}" toName="image" perRegion="true"' in xml
    assert '<Choice value="tomate/maladie/mildiou"/>' in xml and "<Label value=" in xml
    assert MILDIOU in sl.interface(["tomate"]) and "poivron/" not in sl.interface(["tomate"])


def test_fractions_and_split_draw():
    assert sl.parse_fractions("val=1,test=2") == [("val", pytest.approx(1 / 3)),
                                                  ("test", pytest.approx(2 / 3))]  # fmt: skip
    with pytest.raises(ValueError):
        sl.parse_fractions("tuning=1")
    fr = sl.parse_fractions(sl.DEFAULT_FRACTIONS)
    draws = [sl.draw_split(f"cam-{i}/2026-12-{i % 28:02d}", fr) for i in range(400)]
    assert set(draws) == {"train", "val", "test"}
    assert 0.4 < draws.count("train") / 400 < 0.6
    assert sl.draw_split("cam-1/2026-12-01", fr) == sl.draw_split("cam-1/2026-12-01", fr)


def test_loop_end_to_end(tmp_path, data_dir):
    archive = make_archive(tmp_path / "edge")
    journal = data_dir / "serre" / sl.JOURNAL
    queue = tmp_path / "runs" / "active_learning"

    # 1. Selection: uncertain captures only, pre-annotated tasks, journaled.
    sl.main(["--data-dir", str(data_dir), "selectionner", "--archive", str(archive.root),
             "--days", "0", "--k", "6", "--out-dir", str(queue)])  # fmt: skip
    (tasks_file,) = queue.glob("taches_*.json")
    tasks = json.loads(tasks_file.read_text())
    assert len(tasks) == 6
    assert all(t["data"]["image"].startswith("/data/local-files/?d=archive/") for t in tasks)
    selected = jr.image_ids(jr.read(journal), "selection")
    assert selected == {t["data"]["image_id"] for t in tasks}
    assert all(e["raisons"] and e["taches"] == tasks_file.name for e in jr.read(journal))

    # 2. Label Studio (simulated): 4 annotated, 1 cancelled, 1 left in the queue.
    export = [annotate(t, i) for i, t in enumerate(tasks[:5])] + [{**tasks[5], "annotations": []}]
    export_path = tmp_path / "export.json"
    export_path.write_text(json.dumps(export))
    rep = sl.importer(export_path, archive.root, data_dir, fractions="train=1,val=1,test=1")
    assert len(rep.annotees) == 4 and len(rep.annulees) == 1 and rep.en_attente == 1
    assert rep.crops == 4 and not rep.introuvables
    serre = data_dir / "serre"
    for image_id in rep.annotees:
        assert (serre / "images" / f"{image_id}.jpg").exists()  # out of the circular archive
    ann = json.loads((serre / sl.ANNOTATIONS).read_text())
    assert [t["data"]["image_id"] for t in ann] == sorted(rep.annotees)
    by_id = {t["data"]["image_id"]: t for t in ann}
    crops = sorted((serre / "crops").rglob("*.jpg"))
    assert len(crops) == 4 and all(c.parent.relative_to(serre / "crops").parts[1:] ==
                                   tuple(MILDIOU.split("/")) for c in crops)  # fmt: skip
    for c in crops:  # crop of the first leaf, margin 0.1, in the frozen split of its image
        image_id = c.stem.rsplit("_", 1)[0]
        assert c.parent.relative_to(serre / "crops").parts[0] == by_id[image_id]["data"]["split"]
        assert cv2.imread(str(c)).shape[:2] == pytest.approx((60, 48), abs=1)

    # Re-importing the same export changes nothing; a correction is journaled again.
    n_events = len(jr.read(journal))
    rep2 = sl.importer(export_path, archive.root, data_dir, fractions="test=1")
    assert rep2.inchangees == 4 and not rep2.annotees and len(jr.read(journal)) == n_events
    assert rep2.splits == rep.splits  # frozen, whatever the new fractions
    fixed = json.loads(json.dumps(export))
    fixed[0]["annotations"].append({"id": 999, "result": fixed[0]["annotations"][0]["result"][:1]})
    export_path.write_text(json.dumps(fixed))
    rep3 = sl.importer(export_path, archive.root, data_dir)
    assert rep3.annotees == [tasks[0]["data"]["image_id"]] and rep3.crops == 0
    assert len(list((serre / "crops").rglob("*.jpg"))) == 3  # its old crop removed
    events = jr.read(journal)
    assert [e["evenement"] for e in events].count("annotation") == 5
    assert {e["image_id"] for e in events if e["evenement"] == "annulee"} == {
        tasks[2]["data"]["image_id"]}  # fmt: skip

    # 3. Retraining sets: data/yolo/ with the greenhouse rows, classifier index with the crops.
    manifest, _ = sl.construire(data_dir, pv_per_class=0, index=False)
    rows = manifest[manifest["source"] == "serre"].set_index("path")
    assert len(rows) == 4 and (manifest["source"] == "plantdoc").sum() == 8
    latest = {t["data"]["image_id"]: t for t in fixed}
    for image_id, t in by_id.items():
        r = rows.loc[f"serre/images/{image_id}.jpg"]
        assert r["split"] == t["data"]["split"]
        labels = read_labels(label_path(data_dir / "yolo" / r["image"]))
        assert len(labels) == len(task_regions(latest[image_id]))
        assert {b[0] for b in labels} <= {0, 1}  # feuille, plante kept as annotated
    assert any(b[0] == 1 for p in rows["image"] for b in read_labels(
        label_path(data_dir / "yolo" / p)))  # fmt: skip
    serre_yaml = data_dir / "yolo" / byd.SERRE_YAML
    assert set(rows["split"]) & {"val", "test"}
    cfg = yaml.safe_load(serre_yaml.read_text())
    listed = [line for s in ("val", "test")
              for line in (data_dir / "yolo" / cfg[s]).read_text().splitlines()]  # fmt: skip
    assert len(listed) == (rows["split"] != "train").sum()
    assert all("serre_" in x for x in listed)

    serre_only = tmp_path / "serre_only"
    (serre_only / "serre").mkdir(parents=True)
    shutil.copytree(serre / "crops", serre_only / "serre" / "crops")
    df, _ = bi.build_index(serre_only, workers=1, use_cache=False)
    assert len(df) == 3 and set(df["source"]) == {"serre"} and set(df["classe"]) == {MILDIOU}
    assert (df["sante"] == "anormal").all()
    expected = pd.Series([Path(p).parts[2] for p in df["path"]])
    assert (df["split"].astype(str) == expected).all()

    # 4. Next round: what was queued is never proposed again.
    sl.main(["--data-dir", str(data_dir), "selectionner", "--archive", str(archive.root),
             "--days", "0", "--k", "50", "--out-dir", str(queue)])  # fmt: skip
    second = [p for p in queue.glob("taches_*.json") if p != tasks_file]
    assert second
    again = {t["data"]["image_id"] for t in json.loads(second[0].read_text())}
    assert not again & selected
