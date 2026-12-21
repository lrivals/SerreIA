"""Pots of the simulator in litres of water (docs/22 L10, `sim/substrat.py`)."""

from datetime import UTC, datetime, timedelta

import pytest

from common.mqtt import Actuator
from edge.controller.config import EauSolCfg
from sim.attendus import Bus, check_drainage
from sim.model import MODELES, ZoneModel, ZoneParams
from sim.weather import WeatherState

T0 = datetime(2026, 7, 15, 12, 0, tzinfo=UTC)
SOLEIL = WeatherState(25.0, 800.0, 60.0, 1013.0, 0.0)
NUIT = WeatherState(15.0, 0.0, 80.0, 1013.0, 0.0)
POT = dict(volume_l=10, debit_l_h=60, et_max_l_h=0.2)


def zone(cls=ZoneModel, **pot):
    return cls("z1", ZoneParams(emplacements=["a", "b"], substrats={"a": POT | pot}), seed=1)


def avancer(m, secondes, w=NUIT, pompe=0.0, dt=10.0):
    for i in range(int(secondes / dt)):
        act = {Actuator.POMPE_NUTRI: pompe}
        m.step(T0 + timedelta(seconds=dt * (i + 1)), dt, w, act)
    return m.p.substrats["a"]


@pytest.mark.parametrize("cls", MODELES.values())
def test_water_is_conserved(cls):
    m = zone(cls)
    pot = avancer(m, 6 * 3600, SOLEIL)
    avancer(m, 300, SOLEIL, pompe=1.0)
    avancer(m, 7200)
    stock = pot.teneur(m.soil["a"]) * pot.volume_l
    assert pot.apport_l == pytest.approx(5.0)
    assert 4.5 + pot.apport_l - pot.et_l - pot.drainage_l == pytest.approx(stock)


def test_drained_pot_keeps_its_capacity_and_the_excess_leaves():
    m = zone(et_max_l_h=0)
    pot = avancer(m, 3600)
    assert pot.teneur(m.soil["a"]) == pytest.approx(0.45) and pot.drainage_l == 0
    avancer(m, 60, pompe=1.0)  # one litre in a full pot
    assert pot.teneur(m.soil["a"]) > 0.45  # not drained yet: the probe reads high
    avancer(m, 7200)
    assert pot.teneur(m.soil["a"]) == pytest.approx(0.45, abs=1e-4)
    assert pot.fraction_drainee == pytest.approx(1.0, abs=1e-3)


def test_transpiration_follows_the_light_and_stops_in_a_dry_pot():
    assert avancer(zone(), 3600, SOLEIL).et_l == pytest.approx(0.2)
    assert avancer(zone(), 3600, NUIT).et_l == pytest.approx(0.02)
    m = zone(et_max_l_h=2.0)
    pot = avancer(m, 24 * 3600, SOLEIL)
    assert pot.teneur(m.soil["a"]) == pytest.approx(0.10, abs=0.002)


def test_forced_probe_value_moves_the_water():
    m = zone(et_max_l_h=0)
    m.soil["a"] = 40.0  # forcing `humidite_sol` of a scenario
    pot = avancer(m, 10)
    assert m.soil["a"] == pytest.approx(40.0) and pot.teneur(40.0) == pytest.approx(0.30)


def test_other_pots_and_other_zones_keep_the_simple_model():
    nu = ZoneModel("z1", ZoneParams(emplacements=["a", "b"]), seed=1)
    m = zone()
    for x in (nu, m):
        x.step(T0, 10.0, SOLEIL, {Actuator.POMPE_NUTRI: 1.0})
    assert m.soil["b"] == nu.soil["b"] and m.t == nu.t


def test_the_dose_of_the_controller_drains_the_share_asked_for():
    """`EauSolCfg.apport_l` in a real pot: `drainage` is a share of the water brought."""
    m = zone(et_max_l_h=0)
    cal = EauSolCfg(points=[(20, 0.20), (80, 0.50)], capacite=0.45, teneur_10kpa=0.25, drainage=0.2)
    m.soil["a"] = 50.0
    litres = cal.apport_l(50.0, 10)
    assert litres == pytest.approx(1.25)
    avancer(m, 100, pompe=litres / 100 * 3600 / 60)
    pot = avancer(m, 7200)
    assert pot.apport_l == pytest.approx(1.25)
    assert pot.fraction_drainee == pytest.approx(0.2, abs=0.001)


@pytest.mark.parametrize(
    "change, message",
    [
        ({"points": [[80, 0.5], [20, 0.2]]}, "croissants"),
        ({"teneur_10kpa": 0.5}, "teneur_min <"),
        ({"points": [[0, 0.2], [80, 0.5]]}, "la sonde doit lire"),  # blind under 20 %
    ],
)
def test_impossible_pots_are_refused(change, message):
    with pytest.raises(ValueError, match=message):
        zone(**change)


def test_unknown_emplacement_is_refused():
    with pytest.raises(ValueError, match="emplacements inconnus"):
        ZoneParams(emplacements=["a"], substrats={"z": POT})


def test_each_model_has_its_own_totals():
    params = ZoneParams(emplacements=["a"], substrats={"a": POT})
    un = ZoneModel("z1", params, seed=1)
    avancer(un, 60, pompe=1.0)
    assert ZoneModel("z1", params, seed=1).p.substrats["a"].apport_l == 0


def test_drainage_check_of_the_expected_outcome():
    class Sim:
        models = {"z1": zone(et_max_l_h=0)}

    entree = {"zone": "z1", "emplacement": "a", "min": 0.2, "max": 0.3, "eau_consommee_max": 0.4}
    pot = Sim.models["z1"].p.substrats["a"]
    assert "0 % drainés" in check_drainage(entree, Sim, Bus())  # never watered
    pot.apport_l, pot.drainage_l = 4.0, 1.0
    assert check_drainage(entree, Sim, Bus(soil={"a": [60.0]})) is None
    assert "consommée" in check_drainage(entree, Sim, Bus(soil={"a": [60.0, 50.0]}))
    pot.drainage_l = 2.0
    assert "50 % drainés" in check_drainage(entree, Sim, Bus())
    assert "pas de substrat" in check_drainage(entree | {"emplacement": "b"}, Sim, Bus())
