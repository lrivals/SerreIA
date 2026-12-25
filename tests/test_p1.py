"""Protocol P1 of docs/24 (vision.eval.p1), on synthetic logits: no model, no data/ needed."""

import json
import math

import numpy as np
import pytest

pytest.importorskip("torch")
pytest.importorskip("cv2")
pytest.importorskip("sklearn")

from vision.datasets.dataset import IGNORE_INDEX, LabelSpace  # noqa: E402
from vision.eval import p1  # noqa: E402
from vision.eval.metrics import Predictions, rates_at  # noqa: E402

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
T = {"espece": 1.0, "sante": 1.0, "classe": 1.0}


# --- threshold at a recall ---


def test_threshold_reaches_the_recall_with_the_best_specificity():
    rng = np.random.default_rng(0)
    y = np.r_[np.zeros(300, int), np.ones(200, int)]
    p = np.r_[rng.uniform(0, 0.7, 300), rng.uniform(0.3, 1, 200)]
    for r in (0.90, 0.95):
        s = p1.threshold_at_recall(p, y, r)
        assert rates_at(p, y, s)["recall"] >= r
        # the next anormal score above s breaks the recall
        above = np.min(p[(y == 1) & (p > s)])
        assert rates_at(p, y, above)["recall"] < r
        assert rates_at(p, y, s)["specificite"] >= rates_at(p, y, s - 0.01)["specificite"]


def test_threshold_at_recall_edge_cases():
    assert math.isnan(p1.threshold_at_recall(np.array([0.2, 0.4]), np.array([0, 0]), 0.9))
    # ties: every tied anormal row is counted
    p, y = np.array([0.5, 0.5, 0.5, 0.1]), np.array([1, 1, 1, 0])
    s = p1.threshold_at_recall(p, y, 0.9)
    assert s == 0.5 and rates_at(p, y, s) == {"recall": 1.0, "specificite": 1.0}
    assert p1.threshold_at_recall(np.array([0.8]), np.array([1]), 0.0) == 0.8


# --- species oracle ---


def test_classe_especes_follows_the_name_prefix():
    assert p1.classe_especes(LABELS).tolist() == [0, 0, 1, 1]


def test_oracle_masks_the_classes_of_the_other_species():
    logits = np.array([[3.0, 0.0, 1.0, 0.0], [0.0, 0.0, 0.0, 0.0]])
    out = p1.oracle_logits(logits, np.array([1, 0]), p1.classe_especes(LABELS))
    assert np.isneginf(out[0, :2]).all() and out[0, 2:].tolist() == [1.0, 0.0]
    assert out[0].argmax() == 2  # the poivron classe can no longer win on a tomato
    assert np.isneginf(out[1, 2:]).all()
    # a species without any classe keeps the logits of its row
    alone = p1.oracle_logits(logits[:1], np.array([5]), p1.classe_especes(LABELS))
    assert alone.tolist() == logits[:1].tolist()


def test_classe_f1_macro_only_on_the_large_classes():
    y = np.r_[np.zeros(30, int), np.ones(30, int), np.full(5, 2)]
    pred = np.r_[np.zeros(30, int), np.zeros(30, int), np.full(5, 2)]
    r = p1.classe_f1(pred, y, min_crops=20)
    assert r["classes_macro"] == 2 and r["n"] == 65
    assert r["f1_micro"] == pytest.approx(35 / 65)
    assert r["f1_macro"] == pytest.approx((2 / 3 + 0) / 2)  # class 2 (5 crops) left out
    assert math.isnan(p1.classe_f1(pred, y, min_crops=100)["f1_macro"])


# --- bootstrap over scenes ---


def test_scene_bootstrap_moves_whole_scenes():
    rng = np.random.default_rng(1)
    scene_values = rng.normal(0, 1, 40)
    values = np.repeat(scene_values, 25)  # 25 identical crops per scene

    def mean(i):
        return float(values[i].mean())

    grouped = p1.scene_bootstrap(mean, np.repeat(np.arange(40), 25), n_boot=400)
    per_row = p1.scene_bootstrap(mean, np.arange(1000), n_boot=400)
    assert grouped[1] <= grouped[0] <= grouped[2]
    assert grouped[0] == per_row[0] == pytest.approx(values.mean())
    # crops of a scene are not independent: the honest interval is several times wider
    assert grouped[2] - grouped[1] > 3 * (per_row[2] - per_row[1])
    assert p1.scene_bootstrap(mean, np.repeat(np.arange(40), 25), n_boot=400) == grouped


def test_scene_bootstrap_drops_draws_without_a_value():
    out = p1.scene_bootstrap(lambda i: float("nan"), ["a", "b"], n_boot=10)
    assert all(math.isnan(v) for v in out)


# --- report and verdict ---


def _preds(seed: int, n: int, spread: float, scale: float = 1.0) -> tuple[Predictions, list]:
    """Labels drawn from sigmoid(z), z ~ N(0, spread): calibrated sante logits whose AUROC
    grows with spread, multiplied by scale (the ideal temperature is scale). classe logits
    confuse the species of half the diseased rows."""
    rng = np.random.default_rng(seed)
    z = rng.normal(0, spread, n)
    y = (rng.random(n) < 1 / (1 + np.exp(-z))).astype(int)
    sante = np.stack([-z / 2, z / 2], 1) * scale
    espece = rng.integers(0, 2, n)
    classe = 2 * espece + (1 - y)  # index of the true classe in LABELS.classes
    logits = np.zeros((n, 4))
    logits[np.arange(n), classe] = 2.0
    wrong = (y == 1) & (rng.random(n) < 0.5)
    other = 2 * (1 - espece)  # the disease of the other species
    logits[np.arange(n)[wrong], other[wrong]] = 3.0
    classe[::50] = IGNORE_INDEX
    targets = np.stack([espece, y, classe], 1)
    scenes = [f"s{i // 5}" for i in range(n)]
    return Predictions({"espece": np.zeros((n, 2)), "sante": sante, "classe": logits},
                       targets), scenes  # fmt: skip


def test_p1_success_on_well_separated_and_calibrated_scores():
    val, vsc = _preds(0, 4000, spread=6.0)
    test, scenes = _preds(1, 4000, spread=6.0)
    r = p1.p1_report(val, test, vsc, scenes, T, LABELS, n_boot=200)
    assert r["verdict"] == "SUCCÈS", r["raisons"]
    at = r["seuils"]["0.90"]
    assert at["val_xdomain"]["recall"] >= 0.90
    assert at["specificite_ic"]["bas"] <= at["test_xdomain"]["specificite"]
    assert at["test_xdomain"]["specificite"] <= at["specificite_ic"]["haut"]
    assert r["seuils"]["0.95"]["seuil"] <= at["seuil"]
    assert r["n"] == {"val_xdomain": 4000, "test_xdomain": 4000, "scenes_test": 800}
    # the oracle fixes every confusion between species
    c = r["classe"]
    assert c["espece_oracle"]["f1_micro"] == 1.0 > c["modele"]["f1_micro"]
    assert c["modele"]["n"] == 4000 - 80  # ambiguous rows left out
    json.dumps(r, allow_nan=True)
    md = p1.p1_markdown(r)
    assert "**Verdict P1 : SUCCÈS**." in md and md.count("\n| 0.9") == 2


def test_p1_stop_when_the_auroc_cannot_reach_090():
    val, vsc = _preds(2, 1500, spread=1.0)
    test, scenes = _preds(3, 1500, spread=1.0)
    r = p1.p1_report(val, test, vsc, scenes, T, LABELS, n_boot=200)
    assert r["auroc"]["haut"] < 0.90
    assert r["verdict"] == "ARRÊT" and "AUROC" in r["raisons"][0]


def test_p1_failure_names_the_missed_criteria():
    # separable but badly calibrated: logits ten times too large, temperature left at 1
    val, vsc = _preds(4, 2000, spread=6.0, scale=10.0)
    test, scenes = _preds(5, 2000, spread=6.0, scale=10.0)
    r = p1.p1_report(val, test, vsc, scenes, T, LABELS, n_boot=100)
    assert r["verdict"] == "ÉCHEC"
    assert any("ECE" in m for m in r["raisons"])
    # the right temperature fixes it, and the AUROC does not move
    fixed = p1.p1_report(val, test, vsc, scenes, {**T, "sante": 10.0}, LABELS, n_boot=100)
    assert fixed["verdict"] == "SUCCÈS", fixed["raisons"]
    assert fixed["auroc"]["valeur"] == pytest.approx(r["auroc"]["valeur"])
    assert fixed["ece_sante"]["avant"] == pytest.approx(r["ece_sante"]["avant"])
    assert "ÉCHEC** : ECE" in p1.p1_markdown(r)


def test_p1_refuses_misaligned_scenes():
    val, vsc = _preds(0, 100, spread=3.0)
    with pytest.raises(ValueError, match="scènes"):
        p1.p1_report(val, val, vsc, ["s"] * 99, T, LABELS, n_boot=10)


def test_markdown_without_val_xdomain():
    assert "Non mesuré" in p1.p1_markdown(None)


def test_draws_without_an_anormal_val_row_are_dropped():
    # 2 val scenes, one all healthy: about one draw in four has no anormal row, hence no
    # threshold; such draws must not count as recall 0 / specificity 1
    test, scenes = _preds(7, 1000, spread=6.0)
    pv = np.array([[0.0, -3.0]] * 10 + [[0.0, 3.0]] * 10)
    val = Predictions(
        {"espece": np.zeros((20, 2)), "sante": pv, "classe": np.zeros((20, 4))},
        np.stack(
            [np.zeros(20, int), np.r_[np.zeros(10, int), np.ones(10, int)], np.zeros(20, int)], 1
        ),
    )
    vsc = ["a"] * 10 + ["b"] * 10
    r = p1.p1_report(val, test, vsc, scenes, T, LABELS, n_boot=200)
    at = r["seuils"]["0.90"]
    assert at["rappel_ic"]["bas"] > 0.5 and at["specificite_ic"]["haut"] < 1.0


def test_verdict_without_a_measurable_auroc():
    test, scenes = _preds(8, 200, spread=6.0)
    test.targets[:, 1] = 0  # only healthy crops
    val, vsc = _preds(9, 200, spread=6.0)
    r = p1.p1_report(val, test, vsc, scenes, T, LABELS, n_boot=20)
    assert r["verdict"] == "NON MESURÉ" and "AUROC" in r["raisons"][0]
