"""A single source for the vision thresholds (docs/18 C7): `vision:` of regles.yaml, the
`decision:` block of edge/config.yaml and `risque.hr_vision` of serre.yaml, read by
risk.py, vision_rules.py and vision_alerts.py."""

from datetime import timedelta

import yaml

from common.decision import DecisionRule, load_decision
from common.mqtt import SensorReading
from edge.controller import risk
from edge.controller.config import (
    DEFAULT_CONFIG,
    ROOT,
    Greenhouse,
    ReglesCfg,
    SerreCfg,
    VisionCfg,
)
from edge.controller.state import GreenhouseState
from edge.controller.vision_alerts import VisionAlertConfig, VisionAlerter, load_config
from edge.controller.vision_rules import VisionRules

from .controller_utils import NIGHT, NOON, ctx, feed, feed_captures, greenhouse, minutes
from .test_risk import humid_night
from .test_risk import vision as risk_vision
from .test_vision_alerts import T0, result

REGLES = ROOT / "edge/controller/regles.yaml"
FLAT = ("confirmations", "classe_conf_min", "anomalie_seuil", "recapture_s", "expiration_s",
        "hr_abaissement", "hr_abaissement_h", "hr_min_abaissement", "surface_baisse",
        "surface_fenetre_h", "brumisation_s", "fin_sans_cause_s", "validation")  # fmt: skip


def serre_raw(regles: dict | None = None, **risque) -> dict:
    raw = yaml.safe_load(DEFAULT_CONFIG.read_text())
    if regles is not None:
        raw["regles"] = regles
    raw["risque"] = {**raw.get("risque", {}), **risque}
    return raw


def gh_with(regles: dict, **risque) -> Greenhouse:
    cfg = SerreCfg.model_validate(serre_raw(regles, **risque))
    return Greenhouse(cfg, cfg.load_recipes())


def edge_yaml(tmp_path, **decision):
    path = tmp_path / "edge.yaml"
    path.write_text(yaml.safe_dump({"decision": decision}))
    return str(path)


# --- loading -------------------------------------------------------------------------------


def test_vision_block_of_the_repository_is_read():
    raw = yaml.safe_load(REGLES.read_text())
    assert "vision" in raw and "confirmations" not in raw  # moved into the block
    gh = greenhouse()
    assert gh.regles.vision == VisionCfg.model_validate(raw["vision"])
    assert gh.regles.confirmations == gh.regles.vision.confirmations == 3  # agent catalogue
    assert gh.decision == load_decision(ROOT / "edge/config.yaml")[0]


def test_without_vision_block_defaults_are_the_former_constants():
    """Behaviour unchanged for a regles.yaml written before C7 (no `vision:` block)."""
    old = {k: v for k, v in yaml.safe_load(REGLES.read_text()).items() if k in FLAT}
    regles = ReglesCfg.model_validate({**old, "confirmations": 3})
    v = regles.vision
    assert v == VisionCfg() and v.confirmations == 3 and v.mode == "consecutif"
    assert v.anomalie_hors_taxonomie == 0.6 and v.hr_duree_h == 6.0
    assert v.maladies_humides == ("mildiou", "cladosporiose", "septoriose")
    assert DecisionRule().seuil == 0.6  # former risk.VISION_SEUIL
    cfg = VisionAlertConfig()
    assert cfg.hr_seuil == 85.0 and cfg.regle == DecisionRule() and cfg.vision == VisionCfg()


def test_legacy_top_level_confirmations_goes_to_the_vision_block():
    assert ReglesCfg(confirmations=2).vision.confirmations == 2
    both = ReglesCfg.model_validate({"confirmations": 2, "vision": {"confirmations": 4}})
    assert both.vision.confirmations == 4  # the block wins


def test_missing_decision_file_falls_back_to_the_default_rule(tmp_path):
    gh = gh_with({"vision": {"decision": str(tmp_path / "absent.yaml")}})
    assert gh.decision == DecisionRule()


# --- risk.py -------------------------------------------------------------------------------


def mildew_state(n, conf=0.9):
    s = GreenhouseState()
    humid_night(s, 2, hr=88)
    for i in range(n):
        s.zone("z1").on_vision(risk_vision(i, conf=conf))
    return s


def mildew_seen(gh, n, conf=0.9):
    return risk.mildew_risk(ctx(gh, mildew_state(n, conf), "z1", NIGHT)).vision


def test_risk_reads_confirmations_from_the_vision_block():
    assert mildew_seen(greenhouse(), 2) == []  # 3 by default
    gh = gh_with({"vision": {"confirmations": 2}})
    assert len(mildew_seen(gh, 2)) == 2
    p = risk.mildew(ctx(gh, mildew_state(2), "z1", NIGHT))[0]
    assert p.preuves.vision[0].confirmations == 2 and "(2 captures)" in p.explication


def test_risk_uses_the_seuil_of_the_shared_decision_rule(tmp_path):
    assert len(mildew_seen(greenhouse(), 3, conf=0.9)) == 3
    strict = gh_with({"vision": {"decision": edge_yaml(tmp_path, seuil=0.95)}})
    assert strict.decision.seuil == 0.95
    assert mildew_seen(strict, 3, conf=0.9) == []
    assert len(mildew_seen(strict, 3, conf=0.96)) == 3


def test_risk_threshold_is_inclusive_like_the_shared_rule():
    assert len(mildew_seen(greenhouse(), 3, conf=0.6)) == 3  # score >= seuil


def test_risk_uses_risque_hr_vision():
    """Mildew seen, HR 88 % for 2 h (not wet long enough): humid for 85 %, not for 90 %."""
    assert risk.mildew_risk(ctx(greenhouse(), mildew_state(3), "z1", NIGHT)).conditions
    dry = gh_with(None, hr_vision=90.0)
    assert not risk.mildew_risk(ctx(dry, mildew_state(3), "z1", NIGHT)).conditions


# --- vision_rules.py -----------------------------------------------------------------------


def test_vision_rules_read_confirmations_from_the_vision_block():
    def decided(gh):
        state = GreenhouseState()
        for sensor, v in (("humidite", 92), ("temperature", 20)):
            feed(state, "z1", sensor, v, NOON - minutes(30))
            feed(state, "z1", sensor, v, NOON + minutes(10))
        feed_captures(state, "z1", "tomate/maladie/mildiou", NOON, n=2)
        props = VisionRules().evaluate(ctx(gh, state, "z1", NOON + minutes(10)))
        return sorted(p.regle.id for p in props)

    assert decided(greenhouse()) == []  # 2 captures, 3 needed
    gh = gh_with({"vision": {"confirmations": 2}})
    assert decided(gh) == ["maladie.mildiou.isolement", "maladie.mildiou.plante"]


# --- vision_alerts.py ----------------------------------------------------------------------


def humid_for(a: VisionAlerter, hours: float, hr: float):
    r = SensorReading(ts=T0 - timedelta(hours=hours), noeud="n", valeur=hr, unite="%",
                      qualite="ok")  # fmt: skip
    a.on_sensor("z1", "humidite", r)


def test_load_config_of_the_repository_reproduces_the_former_defaults():
    cfg = load_config()
    assert cfg.vision == VisionCfg() and cfg.hr_seuil == 85.0
    assert cfg.regle == load_decision(ROOT / "edge/config.yaml")[0]


def test_load_config_without_serre_yaml_uses_defaults(tmp_path):
    cfg = load_config(tmp_path / "absent.yaml")
    assert cfg.vision == VisionCfg() and cfg.hr_seuil == 85.0


def test_vision_alerts_follow_the_yaml(tmp_path):
    regles = {"vision": {"confirmations": 2, "hr_duree_h": 1, "maladies_humides": ["oidium"],
                         "decision": edge_yaml(tmp_path, seuil=0.95)}}  # fmt: skip
    serre = tmp_path / "serre.yaml"
    serre.write_text(yaml.safe_dump(serre_raw(regles, hr_vision=90.0, hr_vision_fin=80.0)))
    cfg = load_config(serre)
    assert cfg.vision.confirmations == 2 and cfg.hr_seuil == 90.0 and cfg.regle.seuil == 0.95

    a = VisionAlerter(cfg)  # 0.9 < 0.95: never abnormal
    assert [a.on_vision("z1", result(i)) for i in range(3)] == [None] * 3
    b = VisionAlerter(cfg)
    humid_for(b, 2, 95)  # > 90 % for 2 h > 1 h
    alerts = [b.on_vision("z1", result(i, conf=0.97, classe="tomate/maladie/oidium"))
              for i in range(2)]  # fmt: skip
    assert alerts[0].niveau == "info" and alerts[1].niveau == "critique"  # N = 2
    assert "humidité > 90 %" in alerts[1].message and "sur 2 captures" in alerts[1].message
    c = VisionAlerter(cfg)
    humid_for(c, 2, 88)  # below risque.hr_vision = 90
    alerts = [c.on_vision("z1", result(i, conf=0.97, classe="tomate/maladie/oidium"))
              for i in range(2)]  # fmt: skip
    assert alerts[1].niveau == "warning"

    # --edge-config replaces the file named by vision.decision.
    assert load_config(serre, tmp_path / "edge.yaml").regle.seuil == 0.95
    other = tmp_path / "other.yaml"
    other.write_text(yaml.safe_dump({"decision": {"seuil": 0.5}}))
    assert load_config(serre, other).regle.seuil == 0.5


def test_out_of_taxonomy_threshold_comes_from_the_vision_block():
    cfg = VisionAlertConfig(vision=VisionCfg(anomalie_hors_taxonomie=0.95))
    a = VisionAlerter(cfg, vision_auto=lambda cam: False)
    weird = [result(i, sante="sain").model_copy(update={"score_anomalie": 0.9}) for i in range(3)]
    assert [a.on_vision("z1", r) for r in weird] == [None] * 3  # 0.9 < 0.95
