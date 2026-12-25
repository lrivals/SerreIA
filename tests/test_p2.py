"""Protocol P2 of docs/24 (vision.eval.p2), on synthetic scenes with a fake detector and a
fake classifier: no model, no data/ needed."""

import json

import numpy as np
import pytest

pytest.importorskip("torch")
pytest.importorskip("albumentations")
cv2 = pytest.importorskip("cv2")

from common.decision import CropFilter, DecisionRule  # noqa: E402
from vision.eval import p2  # noqa: E402
from vision.eval.two_stage import Scene, TwoStagePipeline  # noqa: E402

BOX = [10.0, 10.0, 90.0, 90.0]


def _scenes(tmp_path, p_sick, p_healthy, name):
    """One leaf per scene, its p_anormal written in the first pixel of the leaf box."""
    rng = np.random.default_rng(0)
    scenes = []
    rows = [(p, "anormal") for p in p_sick] + [(p, "sain") for p in p_healthy]
    for i, (p, sante) in enumerate(rows):
        img = rng.integers(0, 255, (100, 100, 3), np.uint8)  # sharp texture for the filter
        img[10, 10] = int(round(p * 250))
        path = tmp_path / f"{name}_{i}.png"
        cv2.imwrite(str(path), img)
        scenes.append(Scene(path, np.array([BOX]), [sante], [None]))
    return scenes


def _classifier(crops):
    out = []
    for c in crops:
        p = float(c[0, 0, 0]) / 250
        out.append({"espece": "tomate", "sante": "anormal" if p >= 0.5 else "sain",
                    "p_anormal": p, "classe": "", "classe_conf": 1.0})  # fmt: skip
    return out


def _run(val, test, opened):
    def load_test():
        opened.append(True)
        return test

    pipe = TwoStagePipeline(lambda img: (np.array([BOX]), np.array([0.9])), _classifier, 0.0)
    return p2.run_p2(pipe, val, load_test, n_boot=50, detector_map={"test_plantdoc/mAP50": 0.4})


def test_success_measures_test_once_and_proposes_the_block(tmp_path):
    sick = list(np.linspace(0.7, 0.99, 20))
    healthy = list(np.linspace(0.05, 0.4, 20))
    val = _scenes(tmp_path, sick, healthy, "val")
    test = _scenes(tmp_path, sick, healthy, "test")
    opened = []
    r = _run(val, test, opened)
    assert opened == [True]
    assert r["retenue"] == "sans filtre" and r["verdict"] == "SUCCÈS"
    assert r["test"]["image/faux_positifs_sain"] <= 0.15
    assert r["test"]["image/recall_plante_anormale"] >= 0.90
    assert r["n_test"] == 40 and set(r["oracle"]) == {"val", "test"}
    assert "decision:" in r["bloc_edge_config"] and "agregation: max" in r["bloc_edge_config"]
    json.dumps(p2._no_nan(r), default=p2._json_default, allow_nan=False)
    md = p2.p2_markdown(r)
    assert "**Verdict P2 : SUCCÈS**" in md and "mAP@0.5" in md and "```yaml" in md


def test_stop_leaves_test_closed(tmp_path):
    # mixed scores: no rule reaches recall 0.90 under 0.15 false alarms on val
    rng = np.random.default_rng(1)
    val = _scenes(tmp_path, list(rng.uniform(0.1, 0.9, 20)), list(rng.uniform(0.1, 0.9, 20)), "v")
    test = _scenes(tmp_path, [0.9] * 5, [0.1] * 5, "t")
    opened = []
    r = _run(val, test, opened)
    assert opened == [] and r["test"] is None and r["verdict"] == "ARRÊT"
    assert "bloc_edge_config" not in r and set(r["oracle"]) <= {"val"}
    assert "TEST non ouvert" in p2.p2_markdown(r)
    json.dumps(p2._no_nan(r), default=p2._json_default, allow_nan=False)


def _v(name, recall, fp, ecartes):
    return {"nom": name, "filtre": CropFilter(), "regle": DecisionRule(),
            "val": {p2.RECALL: recall, p2.FP: fp, "crops/part_ecartes": ecartes}}  # fmt: skip


def test_choose_variant():
    sans, avec = _v("sans", 0.92, 0.10, 0.0), _v("avec", 0.95, 0.10, 0.10)
    assert p2.choose_variant([sans, avec]) is avec  # the filter raises the recall
    assert p2.choose_variant([sans, _v("avec", 0.92, 0.1, 0.1)]) is sans  # tie: no filter
    assert p2.choose_variant([sans, _v("avec", 0.99, 0.1, 0.25)]) is sans  # too many set aside
    assert p2.choose_variant([_v("sans", 0.85, 0.1, 0), avec]) is avec  # only the filter
    assert p2.choose_variant([_v("sans", 0.85, 0.1, 0), _v("a", 0.99, 0.1, 0.3)]) is None
    none = {"nom": "sans", "filtre": CropFilter(), "regle": None, "val": None}
    assert p2.choose_variant([none, avec]) is avec


def test_verdict():
    assert p2.verdict(None) == "ARRÊT"
    assert p2.verdict({p2.RECALL: 0.9, p2.FP: 0.15}) == "SUCCÈS"
    assert p2.verdict({p2.RECALL: 0.89, p2.FP: 0.1}) == "ÉCHEC"
    assert p2.verdict({p2.RECALL: 0.95, p2.FP: 0.16}) == "ÉCHEC"


def test_failure_does_not_propose_the_block():
    r = {"n_val": 1, "variantes": [], "retenue": "sans filtre", "oracle": {}, "test": None,
         "verdict": "ÉCHEC", "bloc_edge_config": "decision: {}\n"}  # fmt: skip
    md = p2.p2_markdown(r)
    assert "à ne pas reporter" in md and "Bloc proposé" not in md
