"""Shared per capture decision rule and crop filter (docs/15 §4, B0, B2, B3)."""

import math

import numpy as np
import pytest
import yaml

from common.decision import (
    CropFilter,
    DecisionRule,
    laplacian_variance,
    load_decision,
    p_anormal_of,
    rule_yaml,
)
from edge.config import ROOT, load_config


def test_max_rule():
    rule = DecisionRule(agregation="max", seuil=0.5)
    assert rule.decide([0.1, 0.7, 0.2]) == (True, 0.7)
    assert rule.decide([0.1, 0.4]) == (False, 0.4)
    assert rule.decide([]) == (False, 0.0)


def test_k_leaves_rule():
    rule = DecisionRule(agregation="k_feuilles", seuil=0.5, k=2, seuil_fort=0.9)
    assert not rule.decide([0.8, 0.1, 0.2])[0]  # a single leaf, not strong enough
    assert rule.decide([0.8, 0.6, 0.2]) == (True, 0.6)  # 2nd highest decides
    assert rule.decide([0.95, 0.1])[0]  # one very abnormal leaf is enough
    k3 = DecisionRule(agregation="k_feuilles", k=3, seuil=0.5)
    assert k3.score([0.9, 0.8]) == 0.9  # fewer than k leaves: only the strong one counts
    assert k3.score([0.8, 0.7]) == 0.0


def test_topk_mean_and_weighted_rules():
    topk = DecisionRule(agregation="topk_moyenne", topk=2, seuil=0.5)
    assert topk.score([0.9, 0.3, 0.1]) == pytest.approx(0.6)
    w = DecisionRule(agregation="pondere", seuil=0.5)
    # A big healthy leaf outweighs a small abnormal one.
    assert w.score([0.9, 0.1], aire=[1, 9]) == pytest.approx(0.18)
    assert w.score([0.9, 0.1], aire=[1, 9], conf=[1, 0]) == pytest.approx(0.9)
    assert w.score([0.9, 0.1]) == pytest.approx(0.5)


@pytest.mark.parametrize("agregation", ["max", "k_feuilles", "topk_moyenne", "pondere"])
def test_nan_leaves_ignored_and_score_independent_of_seuil(agregation):
    p = [0.8, math.nan, 0.6, 0.2]
    aire = [1, 100, 2, 3]
    a = DecisionRule(agregation=agregation, seuil=0.3).score(p, aire)
    b = DecisionRule(agregation=agregation, seuil=0.9).score(p, aire)
    assert a == b and not math.isnan(a)
    assert DecisionRule(agregation=agregation).score([math.nan]) == 0.0


def test_p_anormal_of_binary_sante():
    assert p_anormal_of("anormal", 0.8) == 0.8
    assert p_anormal_of("sain", 0.8) == pytest.approx(0.2)


def test_crop_filter():
    rng = np.random.default_rng(0)
    img = rng.integers(0, 255, (300, 400, 3), np.uint8)
    img[100:250, 100:250] = 128  # flat area: no sharpness
    f = CropFilter(actif=True, cote_min_px=64)
    assert f.exploitable(img, (10, 10, 100, 100))
    assert not f.exploitable(img, (10, 10, 50, 200))  # side < 64
    assert CropFilter().exploitable(img, (10, 10, 20, 20))  # inactive: everything passes
    bord = CropFilter(actif=True, ecarter_bord=True)
    assert not bord.exploitable(img, (0, 50, 100, 150))
    assert bord.exploitable(img, (10, 50, 110, 150))
    flou = CropFilter(actif=True, flou_min=10.0)
    assert not flou.exploitable(img, (110, 110, 240, 240))
    assert flou.exploitable(img, (0, 0, 90, 90))
    assert laplacian_variance(np.zeros((2, 2))) == 0.0


def test_edge_config_and_yaml_roundtrip(tmp_path):
    cfg = load_config(ROOT / "edge" / "config.yaml")
    rule, filt = load_decision(ROOT / "edge" / "config.yaml")
    assert cfg.decision == rule and cfg.filtre_crops == filt
    assert rule == DecisionRule()  # defaults = the committed configuration
    path = tmp_path / "c.yaml"
    chosen = DecisionRule(agregation="k_feuilles", seuil=0.55, k=3)
    path.write_text(rule_yaml(chosen, CropFilter(actif=True, flou_min=12.5)))
    assert load_decision(path) == (chosen, CropFilter(actif=True, flou_min=12.5))
    assert yaml.safe_load(rule_yaml(chosen))["decision"]["k"] == 3
    empty = tmp_path / "e.yaml"
    empty.write_text("noeud: x\n")
    assert load_decision(empty) == (DecisionRule(), CropFilter())
