"""Watering on the share of available water used, with a calibrated soil probe (docs/22 L10)."""

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from backend.config.export import build_config
from backend.db import models as m
from edge.controller import rules, safety
from edge.controller.coherence import check, known_species
from edge.controller.config import EauSolCfg, SerreCfg
from edge.controller.state import GreenhouseState

from .backend_utils import seeded_db
from .controller_utils import ctx, feed, greenhouse, minutes
from .test_rules import NOON

# 11 L pot of z1-A1: 0.45 at the capacity, 0.25 at −10 kPa, so 0.20 of easily available water.
COURBE = dict(points=[(20, 0.20), (40, 0.30), (80, 0.50)], capacite=0.45, teneur_10kpa=0.25)


def calibrated(**eau_sol):
    gh = greenhouse()
    eau = {e: EauSolCfg(**c) for e, c in eau_sol.items()}
    gh.cfg = gh.cfg.model_copy(update={"eau_sol": eau})
    return gh


def soil(s, a1, a2=70, t=NOON):
    feed(s, "z1", "humidite_sol", a1, t, node="esp32-02", emplacement="z1-A1")
    feed(s, "z1", "humidite_sol", a2, t, node="esp32-02", emplacement="z1-A2")


def test_probe_percentage_to_available_water():
    c = EauSolCfg(**COURBE)
    assert c.teneur(40) == pytest.approx(0.30) and c.teneur(60) == pytest.approx(0.40)
    assert c.teneur(0) == 0.20 and c.teneur(100) == 0.50  # constant beyond the curve
    assert (
        c.eau_consommee(70) == pytest.approx(0) and c.eau_consommee(95) == 0
    )  # at the capacity and above
    assert c.eau_consommee(60) == pytest.approx(0.25)
    assert c.eau_consommee(30) == pytest.approx(1.0) and c.eau_consommee(0) == 1.0


@pytest.mark.parametrize(
    "change, message",
    [
        ({"teneur_10kpa": 0.45}, "teneur_10kpa"),
        ({"points": [(40, 0.30), (20, 0.20), (80, 0.50)]}, "croissants"),
        ({"points": [(20, 0.30), (80, 0.50)]}, "aller de"),  # would miss a drier soil
        ({"points": [(20, 0.20), (80, 0.40)]}, "aller de"),
        ({"capacite": 45}, "less than 1"),  # % instead of a fraction
    ],
)
def test_impossible_curves_are_refused(change, message):
    with pytest.raises(ValidationError, match=message):
        EauSolCfg(**COURBE | change)


def test_unknown_emplacement_is_refused():
    raw = greenhouse().cfg.model_dump()
    with pytest.raises(ValidationError, match="emplacements inconnus"):
        SerreCfg.model_validate(raw | {"eau_sol": {"z1-Z9": COURBE}})


def test_watering_starts_on_the_share_used_with_the_missing_dose():
    gh, s = calibrated(**{"z1-A1": COURBE}), GreenhouseState()
    soil(s, 60)  # 25 % used
    assert rules.soil(ctx(gh, s, "z1", NOON)) == []
    soil(s, 56, t=NOON + minutes(1))  # 0.38: 35 % used, though above the 45 % of the recipe
    (p,) = rules.soil(ctx(gh, s, "z1", NOON + minutes(1)))
    assert p.regle.version == 3 and p.emplacements == ["z1-A1"]
    # 0.07 × 11 L / (1 − 0.2) = 0.9625 L, at half of 120 L/h: 58 s
    assert p.orders[0].duree_s == 58
    assert "35 % de l'eau disponible consommée > 30 %" in p.explication
    raw, used = p.preuves.capteurs
    assert raw.valeur == 56 and raw.seuil is None
    assert used.agregat == "eau_consommee" and used.valeur == 0.35 and used.seuil == 0.3


def test_the_dripper_flow_replaces_the_even_share():
    gh, s = calibrated(**{"z1-A1": COURBE | {"debit_l_h": 90}}), GreenhouseState()
    soil(s, 56)
    (p,) = rules.soil(ctx(gh, s, "z1", NOON))
    assert p.orders[0].duree_s == round(0.9625 / 90 * 3600)
    # both dry: the longest watering, here the small pot on a slow dripper
    gh = calibrated(**{"z1-A1": COURBE | {"debit_l_h": 90}, "z1-A2": COURBE | {"debit_l_h": 9}})
    soil(s, 56, a2=56, t=NOON + minutes(1))
    (p,) = rules.soil(ctx(gh, s, "z1", NOON + minutes(1)))
    assert p.orders[0].duree_s == round(0.07 * 3 / 0.8 / 9 * 3600) == 105


def test_warnings_on_a_calibration_without_volume_and_on_impossible_drippers():
    gh = calibrated(**{e: COURBE | {"debit_l_h": 70} for e in ("z1-A1", "z1-A2")})
    assert [w for w in check(gh.cfg, known_species()) if "goutteurs à 140 L/h" in w]
    zone = gh.cfg.zones[0]
    bare = zone.emplacements[0].model_copy(update={"contenant": None})
    z1 = zone.model_copy(update={"emplacements": [bare, *zone.emplacements[1:]]})
    cfg = gh.cfg.model_copy(update={"zones": [z1, *gh.cfg.zones[1:]]})
    assert [w for w in check(cfg, known_species()) if "z1-A1 : sonde de sol étalonnée sans" in w]
    fine = calibrated(**{"z1-A1": COURBE | {"debit_l_h": 90}}).cfg
    assert not [w for w in check(fine, known_species()) if "goutteurs" in w or "sonde" in w]


def test_large_need_is_split_by_the_pump_limit():
    gh, s = calibrated(**{"z1-A1": COURBE}), GreenhouseState()
    soil(s, 20)
    (p,) = rules.soil(ctx(gh, s, "z1", NOON))
    assert p.orders[0].duree_s == 120  # duree_max_s; the rest after delai_min_s


def test_fixed_duration_without_volume_or_with_an_uncalibrated_dry_pot():
    gh, s = calibrated(**{"z1-A1": COURBE}), GreenhouseState()
    soil(s, 40, a2=30)  # z1-A2 has no curve: dry under the min of its recipe
    (p,) = rules.soil(ctx(gh, s, "z1", NOON))
    assert p.emplacements == ["z1-A1", "z1-A2"] and p.orders[0].duree_s == 45
    zone = gh.cfg.zones[0]
    bare = zone.emplacements[0].model_copy(update={"contenant": None})
    z1 = zone.model_copy(update={"emplacements": [bare, *zone.emplacements[1:]]})
    gh.cfg = gh.cfg.model_copy(update={"zones": [z1, *gh.cfg.zones[1:]]})
    soil(s, 40, t=NOON + minutes(1))
    assert rules.soil(ctx(gh, s, "z1", NOON + minutes(1)))[0].orders[0].duree_s == 45


def test_the_missing_irrigation_alarm_sees_the_same_dry_soil():
    """Raw 56 %, above the recipe min: only the curve says that it is dry."""

    def alarms(gh):
        s, found = GreenhouseState(), []
        for i in range(0, 200, 4):
            soil(s, 56, t=NOON + minutes(i))
            found += safety.watch_zone(ctx(gh, s, "z1", NOON + minutes(i)))
        return [p for p in found if p.regle.id == "securite.irrigation_absente"]

    assert "sol sec en z1-A1" in alarms(calibrated(**{"z1-A1": COURBE}))[0].explication
    assert alarms(greenhouse()) == []


def test_curves_go_through_the_database_and_leave_with_the_emplacement():
    _, sessions = seeded_db("sqlite://")
    with sessions.begin() as s:
        serre = s.scalars(select(m.Serre)).one()
        assert serre.parametres["eau_sol"] == {}
        serre.parametres = {**serre.parametres, "eau_sol": {"z1-A1": COURBE, "z1-Z9": COURBE}}
    with sessions() as s:
        cfg = SerreCfg.model_validate({"config_version": 1, **build_config(s)})
    assert list(cfg.eau_sol) == ["z1-A1"] and cfg.eau_sol["z1-A1"].capacite == 0.45
