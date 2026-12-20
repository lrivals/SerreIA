"""Out of domain tuning split val_xdomain (docs/18 V2), on synthetic data: no data/ needed."""

import math

import numpy as np
import pandas as pd
import pytest

from vision.datasets.build_index import assign_splits, plantdoc_scene, yolo_val_scenes
from vision.eval.metrics import SPEC_MIN, rates_at, threshold_at_specificity


def _crop(split: str, scene: str, i: int, label: str = "Tomato leaf") -> str:
    return f"plantdoc/crops/{split}/{label}/{scene}_{i}.jpg"


def _index(rows: list[tuple[str, int]]) -> pd.DataFrame:
    return pd.DataFrame(
        {"path": [p for p, _ in rows], "groupe": [g for _, g in rows], "source": "plantdoc",
         "classe": "tomate/sain/sain"}
    )  # fmt: skip


# --- threshold at a specificity ---


def test_threshold_reaches_the_specificity_with_the_best_recall():
    rng = np.random.default_rng(0)
    y = np.r_[np.zeros(200, int), np.ones(100, int)]
    p = np.r_[rng.uniform(0, 0.7, 200), rng.uniform(0.3, 1, 100)]
    s = threshold_at_specificity(p, y)
    r = rates_at(p, y, s)
    assert r["specificite"] >= SPEC_MIN
    # any lower threshold breaks the specificity
    below = np.nextafter(np.max(p[(y == 0) & (p < s)]), -np.inf)
    assert rates_at(p, y, below)["specificite"] < SPEC_MIN
    assert r["recall"] >= rates_at(p, y, s + 0.01)["recall"]


def test_threshold_with_ties_and_edge_cases():
    y = np.array([0, 0, 0, 0, 1])
    p = np.array([0.2, 0.2, 0.2, 0.2, 0.9])
    s = threshold_at_specificity(p, y, 0.75)
    assert s > 0.2 and rates_at(p, y, s) == {"recall": 1.0, "specificite": 1.0}
    assert threshold_at_specificity(p, y, 0.0) == 0.0
    assert math.isnan(threshold_at_specificity(np.array([0.5]), np.array([1])))
    assert math.isnan(rates_at(np.array([0.5]), np.array([0]), 0.4)["recall"])


# --- index split ---


def test_plantdoc_scene_is_the_voc_stem():
    assert plantdoc_scene(_crop("train", "a.jpg_b_x", 12)) == "a.jpg_b_x"


def test_val_xdomain_is_the_yolo_tuning_scenes():
    df = _index([(_crop("train", "s1", 0), 1), (_crop("train", "s1", 1), 2),
                 (_crop("train", "s2", 0), 3), (_crop("test", "s1", 0), 4)])  # fmt: skip
    split = assign_splits(df, {"s1"})
    # only PlantDoc TRAIN crops: a TEST scene with the same name stays in test
    assert split.tolist() == ["val_xdomain", "val_xdomain", "test_xdomain", "test_xdomain"]


def test_near_duplicate_of_a_test_crop_leaves_the_tuning_set():
    df = _index([(_crop("train", "s1", 0), 1), (_crop("train", "s1", 1), 9),
                 (_crop("test", "t", 0), 9)])  # fmt: skip
    split = assign_splits(df, {"s1"})
    assert split.tolist() == ["val_xdomain", "test_xdomain", "test_xdomain"]
    assert pd.DataFrame({"g": df["groupe"], "s": split}).groupby("g")["s"].nunique().max() == 1


def test_fallback_draws_whole_scenes():
    rows = [(_crop("train", f"s{k}", i), 10 * k + i) for k in range(50) for i in range(3)]
    df = _index(rows)
    split = assign_splits(df)
    val = df.loc[split == "val_xdomain", "path"].map(plantdoc_scene)
    assert 3 <= val.nunique() <= 8  # about 10 % of the 50 scenes
    assert val.value_counts().eq(3).all()  # every crop of a drawn scene
    assert assign_splits(df).equals(split)  # reproducible


def test_yolo_val_scenes_reads_the_manifest(tmp_path):
    assert yolo_val_scenes(tmp_path) is None
    (tmp_path / "yolo").mkdir()
    pd.DataFrame(
        {
            "path": ["plantdoc/train/a b.jpg", "plantdoc/train/c.png", "plantdoc/test/d.jpg",
                     "plantvillage/x/e.jpg"],
            "source": ["plantdoc", "plantdoc", "plantdoc", "plantvillage"],
            "orig": ["train", "train", "test", "train"],
            "split": ["val", "train", "test", "val"],
        }
    ).to_parquet(tmp_path / "yolo" / "manifest.parquet")  # fmt: skip
    assert yolo_val_scenes(tmp_path) == {"a_b"}


# --- checkpoint selection and evaluation threshold ---


def test_selection_falls_back_to_val():
    pytest.importorskip("torch")
    pytest.importorskip("mlflow")
    from vision.train.train_classifier import selection

    cfg = {"train": {"select_split": "val_xdomain", "select_metric": "sante/rappel_spec85"}}
    assert selection(cfg, True) == ("val_xdomain", "sante/rappel_spec85")
    assert selection(cfg, False) == ("val", "sante/rappel_spec85")
    assert selection({"train": {"select_metric": "m"}}, True) == ("val", "m")
    with pytest.raises(ValueError):
        selection({"train": {"select_split": "test", "select_metric": "m"}}, True)


def test_sante_threshold_is_set_on_val_and_measured_on_test():
    pytest.importorskip("torch")
    pytest.importorskip("mlflow")
    from vision.eval.cross_domain_eval import sante_threshold
    from vision.eval.metrics import Predictions

    def preds(logit_anormal, y):
        z = np.c_[np.zeros(len(y)), np.asarray(logit_anormal, float)]
        targets = np.c_[np.zeros(len(y), int), np.asarray(y), np.zeros(len(y), int)]
        return Predictions({"sante": z.astype(np.float32)}, targets)

    val = preds([-2, -1, 0, 1, 2, 3, 4], [0, 0, 0, 0, 1, 1, 1])
    test = preds([-2, 1.5, 3], [0, 0, 1])
    out = sante_threshold(val, test)
    assert out["val_xdomain"] == {"recall": 1.0, "specificite": 1.0}
    assert out["test_xdomain"]["recall"] == 1.0
    # the 1.5 healthy test crop is above the threshold learnt on val (between 1 and 2)
    assert out["test_xdomain"]["specificite"] == 0.5
    # a temperature changes the threshold value, not the decisions
    hot = sante_threshold(val, test, temperature=2.0)
    assert hot["seuil"] != out["seuil"] and hot["test_xdomain"] == out["test_xdomain"]
