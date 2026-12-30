"""Protocol P3 of docs/24 (vision.eval.p3), on synthetic logits: no model, no data/ needed."""

import json
import math

import numpy as np
import pytest

pytest.importorskip("torch")
pytest.importorskip("cv2")
pytest.importorskip("sklearn")

from vision.eval import p3  # noqa: E402
from vision.eval.metrics import Predictions  # noqa: E402

CLASSES = ["tomate/maladie/mildiou", "tomate/sain/sain", "tomate/maladie/ccmt"]
N_SCENES = 60


def write_run(reports, run_id, gap, seed, scenes=N_SCENES):
    """A run whose sante logits separate the two classes by `gap` (higher: better model). The
    crops are the same for every run, the noise depends on the seed."""
    rng = np.random.default_rng(seed)
    preds, paths = {}, {}
    for split in p3.SPLITS:
        y = np.arange(scenes * 4) % 2
        margin = rng.normal(0, 1, len(y)) + gap * y
        logits = {
            "sante": np.c_[np.zeros(len(y)), margin].astype(np.float32),
            "classe": np.eye(3, dtype=np.float32)[1 - y],
            "espece": np.zeros((len(y), 1), np.float32),
        }
        preds[split] = Predictions(logits, np.c_[np.zeros_like(y), y, 1 - y])
        paths[split] = [f"plantdoc/crops/x/l/{split}{i // 4}_{i % 4}.jpg" for i in range(len(y))]
    (reports / run_id).mkdir(parents=True)
    p3.save_predictions(reports / run_id / p3.PREDICTIONS, preds, paths, CLASSES, CLASSES[:2])


def campaign(reports, gaps_b, gaps_c):
    state = {}
    for name, gaps, first in ((p3.BASE, gaps_b, 0), (p3.CANDIDATE, gaps_c, 100)):
        for i, gap in enumerate(gaps):
            write_run(reports, f"{name[0]}{i}", gap, first + i)
            state[f"{name}/{42 + i}"] = f"{name[0]}{i}"
    (reports / "p3_runs.json").write_text(json.dumps(state), encoding="utf-8")
    return state


def test_better_candidate_is_a_success_and_the_report_says_so(tmp_path):
    campaign(tmp_path, [2.0] * 5, [4.0] * 5)
    out = p3.write_report(tmp_path, n_boot=200)
    report = json.loads((tmp_path / "p3.json").read_text())
    assert report["verdict"] == "SUCCÈS"
    d = report["difference"]
    assert 0 < d["bas"] <= d["valeur"] <= d["haut"] and d["valeur"] >= p3.GAIN_MIN
    assert "**Verdict : SUCCÈS**" in out.read_text(encoding="utf-8")


def test_same_model_is_a_failure(tmp_path):
    report = p3.p3_report(campaign(tmp_path, [2.5] * 5, [2.5] * 5), tmp_path, n_boot=200)
    assert report["verdict"] == "ÉCHEC"
    assert "contient 0" in report["raison"]


def test_unstable_base_asks_for_five_seeds(tmp_path):
    report = p3.p3_report(campaign(tmp_path, [1, 2, 4], [4, 4, 4]), tmp_path, n_boot=20)
    assert report["ecart_type_base"] > p3.STD_MAX
    assert report["verdict"] == "5 GRAINES"


def test_missing_predictions_leave_the_verdict_open(tmp_path):
    state = campaign(tmp_path, [2.0] * 3, [4.0] * 3)
    (tmp_path / "C2" / p3.PREDICTIONS).unlink()
    report = p3.p3_report(state, tmp_path, n_boot=20)
    assert report["verdict"] == "INCOMPLET" and report["difference"] is None
    assert report["manquants"] == [f"{p3.CANDIDATE}/44 (C2)"]
    assert "Prédictions absentes" in p3.markdown(report)
    assert p3.p3_report({}, tmp_path)["verdict"] == "INCOMPLET"


@pytest.mark.parametrize(
    ("std", "n", "diff", "expected"),
    [
        (0.01, 3, (0.06, 0.01, 0.10), "SUCCÈS"),
        (0.01, 3, (0.04, 0.01, 0.07), "ÉCHEC"),  # real but under +0.05
        (0.01, 3, (0.06, -0.01, 0.12), "ÉCHEC"),  # large but not decided
        (0.01, 3, (-0.06, -0.10, -0.01), "ÉCHEC"),
        (0.04, 3, (0.06, 0.01, 0.10), "5 GRAINES"),
        (0.04, 5, (0.06, 0.01, 0.10), "SUCCÈS"),
        (0.01, 2, None, "INCOMPLET"),
        (0.01, 3, (0.06, math.nan, math.nan), "INCOMPLET"),
    ],
)
def test_verdict_rules(std, n, diff, expected):
    d = dict(zip(("valeur", "bas", "haut"), diff, strict=True)) if diff else None
    assert p3.verdict(n, n, std, d)[0] == expected


def test_runs_on_other_crops_are_refused(tmp_path):
    write_run(tmp_path, "a", 2.0, 0)
    write_run(tmp_path, "b", 2.0, 1, scenes=N_SCENES - 1)
    with pytest.raises(ValueError, match="non appariés"):
        p3.p3_report({f"{p3.BASE}/42": "a", f"{p3.CANDIDATE}/42": "b"}, tmp_path)


def test_saved_run_keeps_what_the_report_needs(tmp_path):
    write_run(tmp_path, "a", 3.0, 0)
    run = p3.Run(tmp_path / "a" / p3.PREDICTIONS)
    assert run.classe == 1.0
    assert run.rates()["recall"] == pytest.approx(p3.RECALL, abs=0.08)
    assert run.auroc() > 0.95 and 0 <= run.ece < 0.2
    assert not list((tmp_path / "a").glob("*.part"))
