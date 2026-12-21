"""Calibration of the sante and classe heads (docs/22 L12), on synthetic logits and a tiny
ONNX model: nothing is trained, no data/ needed."""

import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

torch = pytest.importorskip("torch")
pytest.importorskip("onnxruntime")
pytest.importorskip("onnx")

import cv2  # noqa: E402

from edge.vision.backends import OnnxBackend  # noqa: E402
from edge.vision.bundle import bundle_temperature  # noqa: E402
from edge.vision.classifier import EdgeClassifier, head_temperatures  # noqa: E402
from vision.datasets.dataset import IGNORE_INDEX, LabelSpace  # noqa: E402
from vision.eval import cross_domain_eval as cde  # noqa: E402
from vision.eval.metrics import (  # noqa: E402
    Predictions,
    calibration_error,
    confidence_rates,
    confidence_threshold,
    expected_calibration_error,
    negative_log_likelihood,
    reliability_curve,
)
from vision.eval.temperature import (  # noqa: E402
    N_MIN,
    calibrate,
    calibrate_sante,
    fit_heads,
    read_temperatures,
    softmax,
    write_temperature,
)
from vision.eval.two_stage import Scene  # noqa: E402
from vision.export import calibrate_bundle as cb  # noqa: E402
from vision.export import evaluate_backend as eb  # noqa: E402

from .test_edge_vision import LABELS, tiny_classifier  # noqa: E402

CLASSES = 4


def _draw(rng, n: int, k: int, scale: float) -> tuple[np.ndarray, np.ndarray]:
    """Labels drawn from softmax(z), logits returned multiplied by scale: the ideal T is scale."""
    z = rng.normal(0, 1.5, (n, k))
    p = softmax(z)
    y = (rng.random((n, 1)) > p.cumsum(1)).sum(1).clip(0, k - 1)
    return z * scale, y


def _predictions(seed: int, n: int = 6000, sante: float = 2.0, classe: float = 0.5):
    rng = np.random.default_rng(seed)
    zs, ys = _draw(rng, n, 2, sante)
    zc, yc = _draw(rng, n, CLASSES, classe)
    yc[::10] = IGNORE_INDEX  # ambiguous classes
    targets = np.stack([np.zeros(n, int), ys, yc], 1)
    return Predictions({"espece": np.zeros((n, 3)), "sante": zs, "classe": zc}, targets)


# --- one temperature per head ---


def test_each_head_gets_its_own_temperature():
    p = _predictions(0)
    r = fit_heads(p.logits, {h: p.target(h) for h in ("espece", "sante", "classe")})
    assert set(r) == {"sante", "classe"}  # espece is not thresholded
    assert r["sante"]["temperature"] == pytest.approx(2.0, rel=0.1)  # overconfident
    assert r["classe"]["temperature"] == pytest.approx(0.5, rel=0.1)  # underconfident
    assert r["classe"]["n"] == 5400  # rows without a classe skipped
    for h in r.values():
        assert h["ece_apres"] < 0.03 < h["ece_avant"]
        assert h["nll_apres"] < h["nll_avant"]


def test_head_without_enough_labels_keeps_its_logits(tmp_path):
    p = _predictions(1, n=200)
    y = np.full(200, IGNORE_INDEX)
    y[: N_MIN - 1] = 0
    r = fit_heads(p.logits, {"sante": p.target("sante"), "classe": y})
    assert set(r) == {"sante"}
    write_temperature(tmp_path / "best.pt", {"sante": 2.0, "n_crops": 200})
    assert read_temperatures(tmp_path / "best.pt") == {"espece": 1.0, "sante": 2.0, "classe": 1.0}


def test_head_temperatures_reads_old_and_new_forms():
    one = dict.fromkeys(("espece", "sante", "classe"), 1.0)
    assert head_temperatures(None) == one
    assert head_temperatures(1.5) == {**one, "sante": 1.5}  # bundles before L12
    assert head_temperatures({"classe": 0.7}) == {**one, "classe": 0.7}
    for bad in (0.0, -1.0, math.nan, {"classe": math.inf}):
        with pytest.raises(ValueError):
            head_temperatures(bad)


class _FakeClassifier:
    """Logits given by the mean of the crop: only the plumbing of calibrate() is under test."""

    labels = LabelSpace(("tomate",), ("sain", "anormal"), ("a", "b"), 1)

    def __init__(self, n):
        self.z = np.random.default_rng(0).normal(0, 1, (n, 2))

    def logits(self, crops):
        return {h: self.z[: len(crops)] for h in ("espece", "sante", "classe")}


def test_calibrate_uses_the_classes_of_the_scenes(tmp_path):
    cv2.imwrite(str(tmp_path / "s.png"), np.full((40, 40, 3), 90, np.uint8))
    boxes = np.array([[0, 0, 20, 20], [10, 10, 40, 40]], float)
    known = Scene(tmp_path / "s.png", boxes, ["sain", "anormal"], ["a", "b"])
    partly = Scene(tmp_path / "s.png", boxes, ["sain", "anormal"], [None, "inconnue"])
    r = calibrate(_FakeClassifier(200), [known] * 20 + [partly] * 20)
    assert r["n_crops"] == 80 and r["tetes"]["sante"]["n"] == 80
    assert r["tetes"]["classe"]["n"] == 40  # ambiguous or unknown to the model: skipped
    assert r["classe"] == r["tetes"]["classe"]["temperature"]
    # Scenes without classe (greenhouse, older callers): sante alone, flat keys of notebook 05.
    old = calibrate_sante(_FakeClassifier(200), [Scene(known.path, boxes, known.sante)] * 20)
    assert "classe" not in old and old["ece_avant"] == old["tetes"]["sante"]["ece_avant"]


# --- metrics ---


def test_calibration_error_and_curve():
    probs = np.array([[0.8, 0.2]] * 10)
    y = np.array([0] * 6 + [1] * 4)  # 60 % right at 0.8
    assert expected_calibration_error(probs, y) == pytest.approx(0.2)
    assert calibration_error(probs.max(1), y == 0) == pytest.approx(0.2)
    (b,) = reliability_curve(probs, y)
    assert b == {"conf": pytest.approx(0.8), "exactitude": pytest.approx(0.6), "n": 10}
    nll = -(0.6 * math.log(0.8) + 0.4 * math.log(0.2))
    assert negative_log_likelihood(probs, y) == pytest.approx(nll)


def test_confidence_threshold_keeps_the_required_share_of_correct_classes():
    conf = np.array([0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0])
    correct = np.array([0, 0, 1, 0, 1, 0, 1, 1, 1, 1], bool)
    c = confidence_threshold(conf, correct, 0.8)  # 5 of the 6 correct ones
    assert c["seuil"] == 0.5 and c["rappel"] == pytest.approx(5 / 6)
    assert c["exactitude"] == pytest.approx(5 / 6) and c["couverture"] == pytest.approx(0.6)
    assert confidence_rates(conf, correct, 0.7)["rappel"] < 0.8  # the next one breaks it
    assert math.isnan(confidence_threshold(conf, np.zeros(10, bool))["seuil"])


# --- cross-domain report ---


def test_cross_domain_calibration_report(tmp_path):
    preds = {"val_xdomain": _predictions(2), "test_xdomain": _predictions(3)}
    t = {"espece": 1.0, "sante": 2.0, "classe": 0.5}
    r = cde.calibration_report(preds, t)
    for split in preds:
        for head in ("sante", "classe"):
            assert r[split][head]["ece_apres"] < r[split][head]["ece_avant"]
    cde.plot_reliability(r, tmp_path / "fiabilite.png")
    assert (tmp_path / "fiabilite.png").stat().st_size > 0
    assert cde.calibration_table(r).count("\n| ") == 5  # header and 4 rows
    json.dumps(r, allow_nan=False)

    choice = cde.classe_confidence(preds["val_xdomain"], preds["test_xdomain"], t["classe"])
    assert choice["val_xdomain"]["rappel"] >= 0.8
    # drawn from the same law: the test set confirms the choice
    assert choice["test_xdomain"]["rappel"] == pytest.approx(0.8, abs=0.03)
    assert "regles.yaml" in cde.conf_min_line(choice)
    assert "non choisi" in cde.conf_min_line(None)


def test_report_skips_a_split_without_classe():
    p = _predictions(4, n=100)
    p.targets[:, 2] = IGNORE_INDEX
    r = cde.calibration_report({"test": p}, dict.fromkeys(("espece", "sante", "classe"), 1.0))
    assert set(r["test"]) == {"sante"}


# --- bundle and gate ---


def _bundle(tmp_path, **entry) -> Path:
    bundle = tmp_path / "v1"
    bundle.mkdir()
    tiny_classifier(bundle / "clf.onnx")
    man = {"version": "v1", "classifieur": {"onnx": "clf.onnx", "labels": LABELS, **entry}}
    (bundle / "manifest.json").write_text(json.dumps(man))
    return bundle


def _data(tmp_path, n: int = 40) -> pd.DataFrame:
    rng = np.random.default_rng(0)
    (tmp_path / "img").mkdir()
    rows = []
    for i in range(n):
        path = f"img/{i}.png"
        cv2.imwrite(str(tmp_path / path), rng.integers(0, 255, (12, 12, 3), np.uint8))
        rows.append({"path": path, "source": "plantdoc", "split": "val_xdomain", "groupe": i,
                     "espece": "tomate", "sante": ["sain", "anormal"][i % 2],
                     "classe": LABELS["classes"][i % 4], "ambigu": False})  # fmt: skip
    df = pd.DataFrame(rows)
    df.to_parquet(tmp_path / "index.parquet")
    return df


def test_hef_temperature_replaces_the_float_one():
    entry = {"temperature": {"sante": 1.4, "classe": 0.8}}
    assert bundle_temperature(entry, "hailo")["sante"] == 1.4  # not refitted yet
    entry["temperature_hef"] = {"sante": 1.7}
    assert bundle_temperature(entry, "onnx")["sante"] == 1.4
    # no mix of the two fits: classe was not refitted on the HEF
    assert bundle_temperature(entry, "hailo") == {"espece": 1.0, "sante": 1.7, "classe": 1.0}


def test_calibrate_bundle_writes_the_key_of_the_backend(tmp_path, monkeypatch):
    bundle = _bundle(tmp_path, temperature=1.3)
    _data(tmp_path)
    real = eb.make_backend
    monkeypatch.setattr(cb, "make_backend", lambda spec: real(f"onnx:{bundle}"))
    report = cb.calibrate_bundle(bundle, f"har:{bundle}/clf.q.har", tmp_path)
    entry = json.loads((bundle / "manifest.json").read_text())["classifieur"]
    assert entry["temperature"] == 1.3  # the float model keeps its own
    assert entry["temperature_hef"] == {h: r["temperature"] for h, r in report.items()}
    assert set(report) == {"sante", "classe"}

    cb.calibrate_bundle(bundle, None, tmp_path)
    entry = json.loads((bundle / "manifest.json").read_text())["classifieur"]
    assert entry["temperature"] == pytest.approx(entry["temperature_hef"])  # same model here
    # the .har of a bundle is judged with the temperatures of that bundle
    spec = f"har:{bundle}/clf.q.har"
    assert eb.temperatures(spec, {})["sante"] == entry["temperature_hef"]["sante"]
    assert eb.temperatures("har:/ailleurs/x.har", {"temperature": 3.0})["sante"] == 3.0


def test_calibrate_bundle_refuses_an_index_without_the_tuning_split(tmp_path):
    bundle = _bundle(tmp_path)
    before = (bundle / "manifest.json").read_text()
    _data(tmp_path).assign(split="test_xdomain").to_parquet(tmp_path / "index.parquet")
    with pytest.raises(ValueError, match="val_xdomain"):
        cb.calibrate_bundle(bundle, None, tmp_path)
    assert (bundle / "manifest.json").read_text() == before


def test_gate_fails_on_a_miscalibrated_candidate_with_the_same_accuracy(tmp_path):
    bundle, df = _bundle(tmp_path), _data(tmp_path)
    backend = OnnxBackend(bundle / "clf.onnx")
    ref = EdgeClassifier(backend, LABELS)
    # Labels set to the predictions: always right, so the lower the confidence the worse the ECE.
    rows = pd.DataFrame(ref([cv2.imread(str(tmp_path / p))[..., ::-1] for p in df["path"]]))
    df[["sante", "classe"]] = rows[["sante", "classe"]]
    same = eb.compare(ref, EdgeClassifier(backend, LABELS), df, tmp_path)
    assert same["ecart_ece"] == {"sante": 0.0, "classe": 0.0}
    assert eb.verdict({"val": same}, 0.0)

    flat = EdgeClassifier(backend, LABELS, temperature={"sante": 100.0, "classe": 100.0})
    r = eb.compare(ref, flat, df, tmp_path)
    assert set(r["ecart_pts"].values()) == {0.0}  # argmax unchanged
    assert r["ecart_ece"]["classe"] > eb.MAX_ECE
    assert not eb.verdict({"val": r}, 0.0)
    assert eb.verdict({"val": r}, 0.0, max_ece=1.0)
