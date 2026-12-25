"""Protocol P7 of docs/24 (vision.eval.p7), on synthetic logits: no model, no data/ needed."""

import json
import math

import numpy as np
import pytest

pytest.importorskip("torch")
pytest.importorskip("cv2")
pytest.importorskip("sklearn")

from vision.datasets.dataset import IGNORE_INDEX, LabelSpace  # noqa: E402
from vision.eval import p7  # noqa: E402
from vision.eval.metrics import Predictions  # noqa: E402

LABELS = LabelSpace(
    especes=("poivron", "tomate"),
    sante=("sain", "anormal"),
    classes=(
        "poivron/maladie/tache",
        "poivron/sain/sain",
        "tomate/maladie/mildiou",
        "tomate/sain/sain",
    ),
    taxonomy_version=1,
)


# --- threshold at a precision ---


def test_threshold_is_the_lowest_one_that_keeps_the_precision():
    conf = np.array([0.9, 0.8, 0.7, 0.6, 0.5, 0.4])
    correct = np.array([1, 1, 1, 1, 0, 0], bool)
    action = np.ones(6, bool)
    assert p7.threshold_at_precision(conf, action, correct, 0.80, min_kept=1) == 0.5
    assert p7.threshold_at_precision(conf, action, correct, 1.0, min_kept=1) == 0.6
    # too few kept rows: no threshold
    assert math.isnan(p7.threshold_at_precision(conf, action, correct, 1.0, min_kept=5))
    # non actionable rows never count, even confident and wrong
    action[0], correct[0] = False, False
    assert p7.threshold_at_precision(conf, action, correct, 1.0, min_kept=1) == 0.6
    assert math.isnan(p7.threshold_at_precision(conf, np.zeros(6, bool), correct, 0.5, 1))


def test_threshold_keeps_ties_together():
    conf = np.array([0.9, 0.5, 0.5, 0.5])
    correct = np.array([1, 1, 0, 0], bool)
    # at 0.5 the three tied rows come in at once: precision 2/4 < 0.8, so 0.9 is the choice
    assert p7.threshold_at_precision(conf, np.ones(4, bool), correct, 0.8, min_kept=1) == 0.9


def test_rates_count_actions_like_the_controller():
    t = {
        "conf": np.array([0.9, 0.9, 0.9, 0.2, 0.9]),
        "action": np.array([True, True, True, True, False]),
        "correct": np.array([True, False, False, True, True]),
        "malade": np.array([True, True, False, True, False]),
    }
    r = p7.rates(t, 0.5)
    assert r["gardes"] == 3 and r["n"] == 5
    assert r["precision"] == pytest.approx(1 / 3)
    assert r["couverture"] == pytest.approx(1 / 3)  # 1 right action among 3 diseased crops
    assert r["fausses_actions_sains"] == pytest.approx(1 / 2)
    assert math.isnan(p7.rates(t, 0.95)["precision"])
    assert p7.rates(t, 0.5, np.array([0, 3]))["gardes"] == 1


def test_crop_table_needs_the_right_species_and_a_non_sain_classe():
    classe = np.array(
        [
            [5.0, 0, 0, 0],  # poivron/maladie predicted, poivron right: actionable, right
            [0, 5.0, 0, 0],  # poivron/sain predicted: never an action
            [0, 0, 5.0, 0],  # tomate/maladie predicted, species predicted wrong
            [0, 0, 5.0, 0],  # unlabelled classe: left out
        ]
    )
    espece = np.array([[3.0, 0], [3.0, 0], [3.0, 0], [0, 3.0]])
    targets = np.array([[0, 1, 0], [0, 1, 0], [1, 1, 2], [1, 1, IGNORE_INDEX]])
    pr = Predictions({"espece": espece, "sante": np.zeros((4, 2)), "classe": classe}, targets)
    t = p7.crop_table(pr, LABELS, 1.0)
    assert t["action"].tolist() == [True, False, False]
    assert t["correct"].tolist() == [True, False, True]
    assert t["malade"].tolist() == [True, True, True]
    assert t["conf"][0] == pytest.approx(np.exp(5) / (np.exp(5) + 3))
    # restrict keeps only the shared classes; a higher temperature lowers the confidence
    assert len(p7.crop_table(pr, LABELS, 1.0, ["tomate/maladie/mildiou"])["conf"]) == 1
    assert p7.crop_table(pr, LABELS, 2.0)["conf"][0] < t["conf"][0]


# --- report and verdict ---


def _preds(seed: int, n: int, signal: float, base: float = 0.0) -> tuple[Predictions, list]:
    """Half the crops diseased. The margin m of the predicted classe rises the odds that it is
    right by signal per unit (base: log odds at m = 2); a wrong one is another classe at
    random. Species right on 90 % of the crops."""
    rng = np.random.default_rng(seed)
    espece = rng.integers(0, 2, n)
    malade = rng.random(n) < 0.5
    y = 2 * espece + (~malade).astype(int)
    m = rng.uniform(0, 4, n)
    right = rng.random(n) < 1 / (1 + np.exp(-(base + signal * (m - 2))))
    pred = np.where(right, y, (y + rng.integers(1, 4, n)) % 4)
    classe = np.zeros((n, 4))
    classe[np.arange(n), pred] = m
    esp_pred = np.where(rng.random(n) < 0.9, espece, 1 - espece)
    esp_logits = np.zeros((n, 2))
    esp_logits[np.arange(n), esp_pred] = 2.0
    y = y.copy()
    y[::50] = IGNORE_INDEX
    targets = np.stack([espece, malade.astype(int), y], 1)
    scenes = [f"s{i // 5}" for i in range(n)]
    return Predictions({"espece": esp_logits, "sante": np.zeros((n, 2)), "classe": classe},
                       targets), scenes  # fmt: skip


def test_p7_success_when_confidence_tracks_correctness():
    val, vsc = _preds(0, 4000, signal=3.0)
    test, tsc = _preds(1, 4000, signal=3.0)
    r = p7.p7_report(val, test, vsc, tsc, 1.0, LABELS, n_boot=200)
    assert r["verdict"] == "SUCCÈS", r["raisons"]
    c = r["choix"]
    assert c["val_xdomain"]["precision"] >= p7.PRECISION_CIBLE
    assert c["precision_ic"]["bas"] <= c["test_xdomain"]["precision"] <= c["precision_ic"]["haut"]
    assert c["test_xdomain"]["couverture"] >= p7.COUVERTURE_MIN
    # the lowest qualifying threshold: any lower one breaks the precision on val
    tv = p7.crop_table(val, LABELS, 1.0)
    lower = tv["conf"][tv["action"] & (tv["conf"] < c["seuil"])].max()
    assert p7.rates(tv, lower)["precision"] < p7.PRECISION_CIBLE
    assert set(r["references"]) == {"p1", "actuel"}
    assert r["references"]["actuel"]["seuil"] == 0.6
    assert r["n"] == {"val_xdomain": 3920, "test_xdomain": 3920, "scenes_test": 800}
    json.dumps(r, allow_nan=True)
    md = p7.p7_markdown(r)
    assert "**Verdict P7 : SUCCÈS**." in md and md.count("| test |") == 3


def test_p7_failure_when_no_threshold_is_precise_enough_on_val():
    val, vsc = _preds(2, 2000, signal=0.0, base=-1.0)  # about 27 % right, whatever the confidence
    test, tsc = _preds(3, 2000, signal=0.0, base=-1.0)
    r = p7.p7_report(val, test, vsc, tsc, 1.0, LABELS, n_boot=50)
    assert math.isnan(r["choix"]["seuil"]) and r["choix"]["val_xdomain"] is None
    assert r["verdict"] == "ÉCHEC" and "val_xdomain" in r["raisons"][0]
    # the reference thresholds are still measured
    assert r["references"]["p1"]["test_xdomain"]["precision"] < 0.5
    assert "aucun seuil" in p7.p7_markdown(r)


def test_p7_failure_on_test_names_the_missed_criterion():
    val, vsc = _preds(4, 3000, signal=3.0)
    test, tsc = _preds(5, 3000, signal=0.0, base=-1.0)  # the shift breaks the precision
    r = p7.p7_report(val, test, vsc, tsc, 1.0, LABELS, n_boot=100)
    assert r["verdict"] == "ÉCHEC"
    assert any(m.startswith("précision") for m in r["raisons"])


def test_p7_not_measured_without_an_actionable_crop():
    val, vsc = _preds(6, 200, signal=3.0)
    val.logits["classe"][:, [0, 2]] = -10.0  # only sain classes predicted
    test, tsc = _preds(7, 200, signal=3.0)
    r = p7.p7_report(val, test, vsc, tsc, 1.0, LABELS, n_boot=10)
    assert r["verdict"] == "NON MESURÉ"


def test_p7_refuses_misaligned_scenes():
    val, vsc = _preds(0, 100, signal=3.0)
    with pytest.raises(ValueError, match="scènes"):
        p7.p7_report(val, val, vsc, ["s"] * 99, 1.0, LABELS, n_boot=10)
