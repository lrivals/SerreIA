"""Degraded mode of the actuator nodes (docs/18 C4, S2): sim/degraded.py gives the same answers
as firmware/lib/serre_logic/src/degraded.h on the vectors of the Unity tests, uses the
constants of node_config.h, and the simulator falls back when the controller stops."""

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from common.mqtt import Actuator, sante_topic, status_topic
from edge.controller import service
from edge.publisher import LoopbackBus, LoopbackPublisher
from sim import degraded as dg
from sim.faults import Faults, parse_fault
from sim.nodes import ActuatorNode
from sim.simulation import Simulation

FW = Path(__file__).resolve().parents[1] / "firmware"
VECTORS = json.loads((FW / "test/test_logic/degraded_vectors.json").read_text())


def plan(name: str) -> dg.DegradedPlan:
    j = VECTORS["plans"][name]
    return dg.DegradedPlan(
        tuple(j["water_hours"]),
        j["water_s"],
        j["vent_from_h"],
        j["vent_to_h"],
        j["vent_min"],
        j["cycle_s"],
        j["cycle_on_s"],
    )


@pytest.mark.parametrize("case", VECTORS["water"])
def test_water_vectors(case):
    name, h, m, s, expected = case
    assert dg.degraded_water(plan(name), h, m, s) is expected


@pytest.mark.parametrize("case", VECTORS["vent"])
def test_vent_vectors(case):
    name, h, m, expected = case
    assert dg.degraded_vent(plan(name), h, m) is expected


@pytest.mark.parametrize("case", VECTORS["cycle"])
def test_cycle_vectors(case):
    name, since_s, expected = case
    assert dg.degraded_cycle(plan(name), since_s) is expected


@pytest.mark.parametrize("seq", VECTORS["frost"]["sequences"], ids=lambda s: s["nom"])
def test_frost_vectors(seq):
    p = dg.FrostPlan(**VECTORS["frost"]["plan"])
    s = dg.FrostState()
    for t, temp, expected in seq["steps"]:
        assert dg.frost_step(p, s, temp, t) is expected, (t, temp)


@pytest.mark.parametrize("seq", VECTORS["controller"]["sequences"], ids=lambda s: s["nom"])
def test_controller_vectors(seq):
    w, limit = dg.ControllerWatch(), VECTORS["controller"]["limit_ms"]
    w.begin(seq["begin_ms"])
    for kind, t, arg in seq["events"]:
        if kind == "status":
            w.on_status(arg, t)
        elif kind == "broker_lost":
            w.on_broker_lost(arg)
        elif kind == "sante":
            w.on_sante(arg, t)
        else:
            assert w.lost(t, limit) is arg, (kind, t)


@pytest.mark.parametrize("case", VECTORS["fresh"]["cases"])
def test_fresh_vectors(case):
    value, received, now, expected = case
    got = dg.fresh_value(value, received, now, VECTORS["fresh"]["max_age_ms"])
    assert got == expected


def test_unity_reads_the_same_vectors():
    text = (FW / "test/test_logic/test_main.cpp").read_text()
    assert '"degraded_vectors.json"' in text
    for kind in ("water", "vent", "cycle", "frost", "controller", "fresh"):
        assert f'vectors["{kind}"]' in text


def defines(zone: str) -> dict[str, str]:
    """#define of node_config.h as compiled for the actuator node of `zone`."""
    out, keep, stack, taken = {}, True, [], False
    for line in (FW / "include/node_config.h").read_text().splitlines():
        line = line.split("//")[0].strip()
        if m := re.match(r"#(el)?if defined\((\w+)\)", line):
            if not m[1]:
                stack.append(keep)
                taken = False
            keep = stack[-1] and not taken and m[2] == f"ACTUATORS_{zone.upper()}"
            taken = taken or keep
        elif line == "#else":
            keep = stack[-1] and not taken
        elif line == "#endif":
            keep = stack.pop() if stack else True
        elif line.startswith(("#ifndef", "#ifdef")):
            stack.append(keep)
            taken = True
        elif keep and (m := re.match(r"#define (\w+) (.+)", line)):
            out[m[1]] = m[2].strip()
    return out


def num(text: str) -> float:
    return float(re.sub(r"(?<=\d)(UL|f)$", "", text))


@pytest.mark.parametrize("zone", ["z1", "z2"])
def test_constants_match_node_config(zone):
    d = defines(zone)
    p = dg.PLANS[zone]
    assert p.water_hours == tuple(int(h) for h in re.findall(r"\d+", d["DEGRADED_WATER_HOURS"]))
    assert (p.water_s, p.vent_from_h, p.vent_to_h, p.vent_min, p.cycle_s, p.cycle_on_s) == tuple(
        int(num(d[k]))
        for k in (
            "DEGRADED_WATER_S",
            "DEGRADED_VENT_FROM_H",
            "DEGRADED_VENT_TO_H",
            "DEGRADED_VENT_MIN",
            "DEGRADED_CYCLE_S",
            "DEGRADED_CYCLE_ON_S",
        )
    )
    assert dg.FROST == dg.FrostPlan(
        num(d["FROST_BELOW_C"]),
        num(d["FROST_HYSTERESIS_C"]),
        int(num(d["FROST_MAX_ON_S"])),
        int(num(d["FROST_REST_S"])),
    )
    assert dg.MQTT_LOST_MS == num(d["MQTT_LOST_DEGRADED_MS"])
    assert dg.CONTROLLER_LOST_MS == num(d["CONTROLLER_LOST_MS"])
    assert dg.VALUE_MAX_AGE_MS == num(d["MQTT_VALUE_MAX_AGE_MS"])
    assert dg.TANK_MIN_PCT == num(d["TANK_MIN_PCT"])
    # the node watches the status topic of the controller, named after its client id
    assert d["CONTROLLER_STATUS_TOPIC"] == f'"{status_topic(service.NODE)}"'
    assert d["CONTROLLER_SANTE_TOPIC"] == f'"{sante_topic(service.NODE)}"'  # its beat
    assert dg.CONTROLLER_NODE == service.NODE


def test_actuator_nodes_may_read_the_controller_status():
    acl = (Path(__file__).resolve().parents[1] / "backend/mosquitto/acl").read_text()
    for node, zone in (("esp32-04", "z1"), ("esp32-06", "z2")):
        block = acl.split(f"user {node}\n")[1].split("\n\n")[0]
        assert f"topic read {status_topic(service.NODE)}" in block
        assert f"topic read {sante_topic(service.NODE)}" in block
        assert f"topic read serre/{zone}/capteur/temperature" in block


# --- the emulated node -------------------------------------------------------------------

T0 = datetime(2026, 1, 16, 0, 0, tzinfo=UTC)  # 01:00 in Paris, a winter night


def node(zone="z1") -> ActuatorNode:
    acts = [Actuator.VENTILO, Actuator.CHAUFFAGE, Actuator.POMPE_NUTRI]
    n = ActuatorNode("esp32-04", {zone: acts})
    n.start(T0)
    n.on_status(True, T0)
    return n


def reading(value: float):
    from common.mqtt import SensorReading

    return SensorReading(ts=T0, noeud="esp32-01", valeur=value, unite="°C", qualite="ok")


def run(n: ActuatorNode, until_s: int, temp: float | None = None, every_s: int = 30):
    from common.mqtt import SensorType

    for s in range(0, until_s + 1, 10):
        t = T0 + timedelta(seconds=s)
        if temp is not None and s % every_s == 0:
            n.on_reading("z1", SensorType.TEMPERATURE, reading(temp), t)
        n.step(t)


def test_controller_offline_more_than_2_min_starts_the_frost_protection():
    n = node()
    run(n, 60, temp=2.0)
    assert n.degraded_since is None
    n.on_status(False, T0 + timedelta(seconds=60))
    run(n, 180, temp=2.0)  # 2 min after the offline: still normal
    assert n.degraded_since is None and n.level("z1", Actuator.CHAUFFAGE) == 0
    run(n, 200, temp=2.0)
    assert n.degraded_log[-1][1] == "entree: contrôleur absent"
    assert n.level("z1", Actuator.CHAUFFAGE) == 1.0
    n.on_status(True, T0 + timedelta(seconds=210))  # back: everything off, commands again
    run(n, 220, temp=2.0)
    assert n.degraded_since is None and n.level("z1", Actuator.CHAUFFAGE) == 0


def test_frost_protection_without_temperature_stays_off():
    n = node()
    n.on_status(False, T0)
    run(n, 600, temp=None)
    assert n.degraded_since is not None and n.level("z1", Actuator.CHAUFFAGE) == 0


def test_temperature_too_old_is_forgotten():
    from common.mqtt import SensorType

    n = node()
    n.on_status(False, T0)
    n.on_reading("z1", SensorType.TEMPERATURE, reading(2.0), T0)
    run(n, 200)
    assert n.level("z1", Actuator.CHAUFFAGE) == 1.0
    run(n, 310)  # 5 min after the last reading
    assert n.level("z1", Actuator.CHAUFFAGE) == 0


def test_broker_lost_ignores_commands_then_falls_back():
    n = node()
    n.connected = False
    run(n, 130)
    assert n.degraded_log == [(T0 + timedelta(seconds=130), "entree: perte MQTT")]


def test_simulator_alone_does_not_watch_a_controller():
    bus = LoopbackBus()
    sim = Simulation(LoopbackPublisher("sim", bus), T0)
    sim.run(600)
    assert all(n.degraded_since is None for n in sim._actuator_nodes())


def test_controller_crash_in_the_simulator():
    """S1 `controleur_plante`: no tick, LWT offline, nodes in degraded mode after 2 min,
    back to normal at the restart."""
    from edge.controller.config import DEFAULT_CONFIG

    bus = LoopbackBus()
    ctl = service.build(DEFAULT_CONFIG, LoopbackPublisher(service.NODE, bus))
    faults = Faults([parse_fault("deconnexion:pi-controller@10-30", T0)])
    sim = Simulation(LoopbackPublisher("sim", bus), T0, seed=1, faults=faults, controller=ctl)
    ticks = []
    tick = ctl.tick
    ctl.tick = lambda t=None: ticks.append(t) or tick(t)
    sim.run(40 * 60)
    status = [p for t, p in bus.log if t == status_topic(service.NODE)]
    assert status == [b"online", b"offline", b"online"]
    assert not [t for t in ticks if T0 + timedelta(minutes=10) <= t < T0 + timedelta(minutes=30)]
    for n in sim._actuator_nodes():
        (enter, cause), (leave, out) = n.degraded_log
        assert cause == "entree: contrôleur absent" and out == "sortie"
        assert timedelta(minutes=12) < enter - T0 <= timedelta(minutes=12, seconds=10)
        assert timedelta(minutes=30) <= leave - T0 <= timedelta(minutes=30, seconds=10)


def test_frozen_controller_online_but_silent_starts_the_degraded_mode():
    """docs/18 C4: `online`, but no new counters for 2 min; the retained ones given again at
    a reconnection are not a beat."""
    n = node()
    n.on_sante(1, T0)
    n.on_sante(2, T0 + timedelta(seconds=10))
    run(n, 130, temp=2.0)
    assert n.degraded_since is None
    n.on_sante(2, T0 + timedelta(seconds=120))  # the same message: no beat
    run(n, 140, temp=2.0)
    assert n.degraded_log[-1][1] == "entree: contrôleur muet"
    n.on_sante(3, T0 + timedelta(seconds=150))
    run(n, 150, temp=2.0)
    assert n.degraded_log[-1][1] == "sortie"


def test_frozen_controller_in_the_simulator():
    """`muet:pi-controller`: still `online`, no tick and no counters; the nodes fall back
    after 2 min (« contrôleur muet ») and leave at the first beat."""
    from edge.controller.config import DEFAULT_CONFIG

    bus = LoopbackBus()
    ctl = service.build(DEFAULT_CONFIG, LoopbackPublisher(service.NODE, bus))
    faults = Faults([parse_fault("muet:pi-controller@10-30", T0)])
    sim = Simulation(LoopbackPublisher("sim", bus), T0, seed=1, faults=faults, controller=ctl)
    sim.run(40 * 60)
    assert [p for t, p in bus.log if t == status_topic(service.NODE)] == [b"online"]
    beats = [t for t, _ in bus.log if t == sante_topic(service.NODE)]
    assert len(beats) > 100
    for n in sim._actuator_nodes():
        (enter, cause), (leave, out) = n.degraded_log
        assert cause == "entree: contrôleur muet" and out == "sortie"
        assert timedelta(minutes=11, seconds=50) < enter - T0 <= timedelta(minutes=12, seconds=10)
        assert timedelta(minutes=30) <= leave - T0 <= timedelta(minutes=30, seconds=10)


def tank_reading(pct: float, qualite: str = "ok"):
    from common.mqtt import SensorReading

    return SensorReading(ts=T0, noeud="esp32-03", valeur=pct, unite="%", qualite=qualite)


def test_tank_level_received_by_mqtt_backs_up_the_float_switch():
    """tankEmpty(): float switch closed (tank 50 %) but niveau_cuve under TANK_MIN_PCT."""
    from common.mqtt import SensorType

    pump = Actuator.POMPE_NUTRI
    n = node()
    n.tank["z1"] = 50.0
    t = T0 + timedelta(seconds=10)

    def order(at):
        return json.dumps(
            {"v": 1, "ts": at.isoformat(), "action": "on", "duree_s": 60, "source": "regle"}
        ).encode()

    topic = "serre/z1/cmd/pompe_nutri"
    n.on_command(topic, order(t), t)
    assert n.level("z1", pump) == 1.0
    # A low level received: the running pump stops, a new order is refused.
    n.on_reading("z1", SensorType.NIVEAU_CUVE, tank_reading(8.0), t)
    n.step(t)
    assert n.level("z1", pump) == 0 and n.tank_empty("z1", t)
    n.on_command(topic, order(t), t)
    assert n.refused[-1] == (topic, "cuve vide")
    # A reading in error is ignored; 5 min later the low level is forgotten.
    n.on_reading("z1", SensorType.NIVEAU_CUVE, tank_reading(90.0, "erreur"), t)
    assert n.tank_empty("z1", t)
    later = t + timedelta(milliseconds=dg.VALUE_MAX_AGE_MS + 1)
    assert not n.tank_empty("z1", later)
    n.on_command(topic, order(later), later)
    assert n.level("z1", pump) == 1.0
    # At 10 % and above, the pumps may run.
    n.on_reading("z1", SensorType.NIVEAU_CUVE, tank_reading(dg.TANK_MIN_PCT), later)
    assert not n.tank_empty("z1", later)


def test_degraded_watering_respects_the_mqtt_tank_level():
    from common.mqtt import SensorType

    n = node()
    n.tank["z1"] = 50.0
    n.on_status(False, T0)
    n.on_reading("z1", SensorType.NIVEAU_CUVE, tank_reading(5.0), T0)
    n.plan = dg.DegradedPlan((), 0, 10, 18, 10, cycle_s=60, cycle_on_s=60)  # always watering
    run(n, 200)
    assert n.degraded_since is not None and n.level("z1", Actuator.POMPE_NUTRI) == 0
    n.on_reading("z1", SensorType.NIVEAU_CUVE, tank_reading(60.0), T0 + timedelta(seconds=200))
    run(n, 210)
    assert n.level("z1", Actuator.POMPE_NUTRI) == 1.0
