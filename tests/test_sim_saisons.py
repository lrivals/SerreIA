"""Mécanismes des scénarios saisonniers (docs/18 S4) : météo forcée (T° et HR extérieures),
paramètres du modèle d'une zone, actionneur en panne (`actionneur_hs`) et critère `toujours`
des attendus (état réel d'un actionneur tenu sur une fenêtre)."""

from datetime import datetime, timedelta

import pytest

from common.mqtt import ActuatorState, Command, command_raison, encode
from edge.publisher import LoopbackBus, LoopbackPublisher
from sim.attendus import Bus, check_limits
from sim.faults import Faults, parse_fault
from sim.scenario import Scenario
from sim.simulation import Simulation, default_layout
from sim.weather import WeatherState

T0 = datetime.fromisoformat("2026-01-15T20:00+01:00")


def _t(s: float) -> datetime:
    return T0 + timedelta(seconds=s)


def scenario(**kw) -> Scenario:
    raw = dict(nom="test", debut="2026-01-15T20:00+01:00", duree_h=2) | kw
    return Scenario.parse(raw)


def test_outside_temperature_and_humidity_are_forced_in_their_window():
    sc = scenario(meteo={
        "nuages": [{"de": 0, "a": "1h", "couverture": 0.0}],
        "temperature": [{"de": "30min", "a": "1h", "valeur": -5}],
        "humidite": [{"de": "30min", "a": "1h", "valeur": 25}],
    })  # fmt: skip
    assert sc.t_ext == [(_t(1800), _t(3600), -5.0)] and sc.hr_ext == [(_t(1800), _t(3600), 25.0)]
    inj = sc.injector(default_layout())
    w = WeatherState(t_ext=3, rayonnement=275.0, hr_ext=80, pression=1013, nuages=0.5)
    early = inj.weather(_t(60), w)  # clouds only
    assert early.nuages == 0.0 and early.rayonnement == pytest.approx(440.0)
    assert (early.t_ext, early.hr_ext) == (3, 80)
    cold = inj.weather(_t(2400), w)
    assert (cold.t_ext, cold.hr_ext, cold.nuages) == (-5.0, 25.0, 0.0)
    assert inj.weather(_t(3600), w) is w
    with pytest.raises(ValueError, match="vent"):
        scenario(meteo={"vent": [{"de": 0, "a": "1h", "valeur": 3}]})


def test_zone_model_parameters_of_a_scenario():
    sc = scenario(modele={"z1": {"hausse_chauffage": 25}})
    sim = Simulation(LoopbackPublisher("sim", LoopbackBus()), T0, scenario=sc)
    assert sim.models["z1"].p.hausse_chauffage == 25 and sim.models["z2"].p.hausse_chauffage == 10
    with pytest.raises(ValueError, match="puissance"):
        scenario(modele={"z1": {"puissance": 3}})
    with pytest.raises(ValueError, match="z9"):
        scenario(modele={"z9": {"tau_s": 600}}).injector(default_layout())


def test_broken_actuator_is_on_for_the_node_without_effect_on_the_zone():
    f = parse_fault("actionneur_hs:z1/chauffage@10-60", T0)
    faults = Faults([f])
    assert faults.broken("z1", "chauffage", _t(900)) and not faults.broken("z1", "ventilo", _t(900))
    assert not faults.broken("z1", "chauffage", _t(60))
    assert not faults.broken("z2", "chauffage", _t(900))
    with pytest.raises(ValueError, match="actionneur_hs"):
        parse_fault("actionneur_hs:chauffage@10", T0)

    def heated(faults: Faults) -> float:
        bus = LoopbackBus()
        sim = Simulation(LoopbackPublisher("sim", bus), T0, faults=faults)
        cmd = Command(ts=T0, action="on", duree_s=3600, source="controller",
                      raison=command_raison("dec-1", "test"))  # fmt: skip
        bus.publish("serre/z1/cmd/chauffage", encode(cmd))
        t_start = sim.models["z1"].t
        sim.run(1800)
        assert sim.act_nodes["z1"].level("z1", "chauffage") == 1.0  # on for the node
        return sim.models["z1"].t - t_start

    broken = Faults([parse_fault("actionneur_hs:z1/chauffage@0", T0)])
    assert heated(Faults()) > heated(broken) + 3


def _states(*states: tuple[float, str, float | None]) -> Bus:
    log = [("serre/z1/etat/ventilo", encode(ActuatorState(ts=_t(s), action=a, valeur=v)))
           for s, a, v in states]  # fmt: skip
    return Bus.of(log)


def test_always_criterion_on_the_real_state():
    e = {"zone": "z1", "actionneur": "ventilo", "de": "10min", "a": "60min",
         "toujours": {"action": "pwm", "valeur": 100}}  # fmt: skip
    fin = _t(7200)
    ok = _states((0, "pwm", 100), (4000, "off", None))
    assert check_limits(e, ok, T0, fin) is None
    late = _states((0, "off", None), (900, "pwm", 100))
    assert "ventilo off" in check_limits(e, late, T0, fin)
    weak = _states((0, "pwm", 100), (1200, "pwm", 60))
    assert "ventilo pwm 60" in check_limits(e, weak, T0, fin)
    assert check_limits({**e, "toujours": {"action": "pwm"}}, weak, T0, fin) is None
    assert "aucun état" in check_limits(e, _states((3700, "pwm", 100)), T0, fin)
