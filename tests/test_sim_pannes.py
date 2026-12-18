"""Attendus génériques des scénarios de panne d'infrastructure (docs/18 S1) : mode dégradé
des nœuds, version de configuration, rafale de commandes ; coupure du broker en mémoire et
configuration éditée pendant un scénario."""

from datetime import datetime, timedelta

import pytest

from common.mqtt import Command, Decision, command_raison, encode
from edge.publisher import LoopbackBus, LoopbackPublisher
from sim.attendus import Bus, check_config, check_degraded, check_entries, check_limits
from sim.faults import Faults, parse_fault
from sim.scenario import ConfigEdit, Scenario
from sim.simulation import Simulation

T0 = datetime.fromisoformat("2026-07-14T10:00+02:00")


def _t(s: float) -> datetime:
    return T0 + timedelta(seconds=s)


def test_degraded_entry_delay_cause_and_exit():
    logs = {"esp32-04": [(_t(130), "entree: contrôleur absent"), (_t(610), "sortie")]}
    e = {"noeud": "esp32-04", "de": "0min", "a": "10min", "entree_s": [120, 140],
         "sortie_s": 20, "cause": "contrôleur"}  # fmt: skip
    assert check_degraded(e, logs, T0, _t(3600)) is None
    assert "cause" in check_degraded({**e, "cause": "perte MQTT"}, logs, T0, _t(3600))
    assert "entrée après 130 s" in check_degraded({**e, "entree_s": [0, 60]}, logs, T0, _t(3600))
    assert "> 5 s" in check_degraded({**e, "sortie_s": 5}, logs, T0, _t(3600))
    early = {"esp32-04": [(_t(130), "entree: contrôleur absent"), (_t(300), "sortie")]}
    assert "avant la fin" in check_degraded(e, early, T0, _t(3600))
    assert check_degraded(e, {"esp32-04": []}, T0, _t(3600)) == "pas de mode dégradé"
    assert "inconnu" in check_degraded(e, {}, T0, _t(3600))
    never = {"noeud": "esp32-04", "de": "0min", "a": "2min", "jamais": True}
    assert check_degraded(never, logs, T0, _t(3600)) is None
    assert "mode dégradé" in check_degraded({**never, "a": "5min"}, logs, T0, _t(3600))


def test_config_version_from_a_time_until_another():
    log = [(_t(10), 1), (_t(3610), 2)]
    fin = _t(7200)
    assert check_config({"version": 1, "delai_s": 10, "a": "60min"}, log, T0, fin) is None
    assert check_config({"version": 2, "de": "60min", "delai_s": 10}, log, T0, fin) is None
    assert "version 1" in check_config({"version": 2, "de": "60min"}, log, T0, fin)
    assert "version None" in check_config({"version": 1}, log, T0, fin)
    assert "version 2" in check_config({"version": 1, "delai_s": 10}, log, T0, fin)


def _decision(id_, ts, version=1):
    return Decision(id=id_, ts=ts, zone="z1", niveau=0, origine="controller",
                    regle={"id": "a.b", "version": 1}, type="routine", config_version=version,
                    explication="x", statut="executee")  # fmt: skip


def test_burst_of_commands_and_config_version_criterion():
    d = _decision("dec-1", T0, version=2)
    cmds = [Command(ts=_t(5 * i), action="on", duree_s=10, source="controller",
                    raison=command_raison("dec-1", "x")) for i in range(8)]  # fmt: skip
    log = [("serre/z1/decision", encode(d))] + [("serre/z1/cmd/brumisateur", encode(c))
                                                 for c in cmds]  # fmt: skip
    bus, fin = Bus.of(log), _t(3600)
    e = {"commandes_max": 6, "fenetre_s": 60}
    assert "8 commandes en 60 s > 6" in check_limits(e, bus, T0, fin)
    assert check_limits({**e, "fenetre_s": 20}, bus, T0, fin) is None
    assert check_limits({**e, "zone": "z2"}, bus, T0, fin) is None
    res = check_entries(
        {
            "attendus": [{"nom": "v2", "config_version": 2}],
            "interdits": [{"nom": "v1", "config_version": 1}],
        },
        bus,
        T0,
        fin,
    )
    assert res.ok
    res = check_entries({"attendus": [{"nom": "v3", "config_version": 3}]}, bus, T0, fin)
    assert not res.ok


def test_config_edits_are_cumulative_and_a_broken_file_keeps_the_valid_text():
    sc = Scenario.parse(
        {
            "nom": "x",
            "debut": T0,
            "duree_h": 1,
            "configs": [
                {"t": "20min", "casse": True},
                {"t": "10min", "remplacer": [["config_version: 1", "config_version: 2"]]},
            ],
        }
    )
    assert [c.casse for c in sc.configs] == [False, True]
    valid, text = sc.configs[0].apply("config_version: 1\nzones: []\n")
    assert valid == text == "config_version: 2\nzones: []\n"
    valid, text = sc.configs[1].apply(valid)
    assert valid == "config_version: 2\nzones: []\n" and text.endswith("zones: [cassé\n")
    with pytest.raises(ValueError, match="absent"):
        ConfigEdit(T0, [("introuvable", "x")]).apply(valid)


def test_broker_down_loses_every_message_and_the_nodes_fall_back():
    bus = LoopbackBus()
    faults = Faults([parse_fault("deconnexion:broker@1-6", T0)])
    assert faults.disconnected("esp32-01", _t(120)) and faults.broker_down(_t(120))
    assert not faults.disconnected("pi-controller", _t(120), broker=False)
    sim = Simulation(LoopbackPublisher("sim", bus), T0, faults=faults)
    sim.run(60)
    n = len(bus.log)
    sim.run(290)  # until 5:50, the broker is back at 6:00
    assert len(bus.log) == n
    sim.run(60)
    assert len(bus.log) > n
    node = sim.act_nodes["z1"]
    assert [m for _, m in node.degraded_log] == ["entree: perte MQTT", "sortie"]
    assert node.degraded_log[0][0] - T0 == timedelta(minutes=3)
