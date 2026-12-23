"""Controller end to end on the in-memory bus: decision before command, traceability,
arbitration, safety refusals, alert latching; with the simulator (docs/06 §4–5, docs/10)."""

import json
from datetime import UTC, datetime

from common.mqtt import Command, Decision, decode, parse_raison
from edge.controller.service import Controller
from edge.publisher import LoopbackBus, LoopbackPublisher
from sim.faults import Faults, parse_fault
from sim.simulation import Simulation

from .controller_utils import NOON, feed, feed_captures, greenhouse, minutes, set_actuator


def controller():
    bus = LoopbackBus()
    ctl = Controller(greenhouse(), LoopbackPublisher("pi-controller", bus))
    ctl.subscribe()
    return ctl, bus


def messages(bus, kind):
    return [(t, decode(t, p)) for t, p in bus.log if f"/{kind}" in t]


def test_decision_precedes_command_and_is_referenced():
    ctl, bus = controller()
    feed(ctl.state, "z1", "temperature", 29.0, NOON)
    set_actuator(ctl.state, "z1", "ventilo", "off", NOON)
    out = ctl.tick(NOON)
    topics = [t for t, _ in out]
    i = topics.index("serre/z1/cmd/ventilo")
    decision = out[i - 1][1]
    assert isinstance(decision, Decision) and topics[i - 1] == "serre/z1/decision"
    cmd = out[i][1]
    assert isinstance(cmd, Command)
    dec_id, text = parse_raison(cmd.raison)
    assert dec_id == decision.id and "T°" in text
    assert decision.config_version == 1 and decision.statut == "executee"
    assert decision.actions == ["cmd:ventilo pwm 100 %"]
    published = [json.loads(p)["id"] for t, p in bus.log if t == "serre/z1/decision"]
    assert decision.id in published  # on the bus too

    # Same state at the next tick: nothing new (command pending, then confirmed).
    assert not [t for t, _ in ctl.tick(NOON + minutes(0.2)) if "/cmd/" in t]
    set_actuator(ctl.state, "z1", "ventilo", "pwm", NOON, 100)
    assert "serre/z1/cmd/ventilo" not in [t for t, _ in ctl.tick(NOON + minutes(1))]


def test_safety_off_wins_and_refusal_is_traced_once():
    ctl, _ = controller()
    feed(ctl.state, "z1", "temperature", 36.0, NOON)
    set_actuator(ctl.state, "z1", "chauffage", "on", NOON)
    out = ctl.tick(NOON)
    cmds = {t: m for t, m in out if "/cmd/" in t}
    assert cmds["serre/z1/cmd/chauffage"].action == "off"
    assert cmds["serre/z1/cmd/chauffage"].source == "safety"
    alerts = [m for t, m in out if t.endswith("/alerte")]
    assert any(a.niveau == "critique" for a in alerts)

    # Empty tank: the circulation cycle is refused, traced as bloquee_securite, once.
    feed(ctl.state, "z2", "niveau_cuve", 2.0, NOON, node="esp32-03")
    out = ctl.tick(NOON + minutes(1))
    blocked = [m for t, m in out if t == "serre/z2/decision" and m.statut == "bloquee_securite"]
    assert blocked and blocked[0].regle.id == "hydro.circulation"
    assert not [t for t, _ in out if t == "serre/z2/cmd/pompe_nutri"]
    feed(ctl.state, "z2", "niveau_cuve", 2.0, NOON + minutes(2), node="esp32-03")
    again = ctl.tick(NOON + minutes(2))
    assert not [m for t, m in again if t == "serre/z2/decision" and m.statut == "bloquee_securite"]


def test_alert_latched_then_end_reported():
    ctl, _ = controller()
    feed(ctl.state, "z2", "ph", 8.5, NOON, node="esp32-03")
    first = [m for t, m in ctl.tick(NOON) if t.endswith("/alerte")]
    assert [a.niveau for a in first if "pH" in a.message] == ["critique"]
    feed(ctl.state, "z2", "ph", 8.5, NOON + minutes(1), node="esp32-03")
    assert not [
        m for t, m in ctl.tick(NOON + minutes(1)) if t.endswith("/alerte") and "pH" in m.message
    ]
    feed(ctl.state, "z2", "ph", 6.0, NOON + minutes(2), node="esp32-03")
    end = [m for t, m in ctl.tick(NOON + minutes(2)) if t.endswith("/alerte")]
    assert any(a.niveau == "info" and "pH revenu" in a.message for a in end)


def test_simulation_with_controller_regulates():
    bus = LoopbackBus()
    gh = greenhouse()
    ctl = Controller(gh, LoopbackPublisher("pi-controller", bus))
    start = datetime(2026, 7, 15, 8, 0, tzinfo=UTC)  # summer morning
    faults = Faults([parse_fault("cuve_vide:z2@60", start)])
    sim = Simulation(LoopbackPublisher("sim", bus), start, seed=1, faults=faults, controller=ctl)
    sim.run(3 * 3600)
    decisions = [m for _, m in messages(bus, "decision")]
    cmds = messages(bus, "cmd")
    assert decisions and cmds
    by_id = {d.id for d in decisions}
    assert all(parse_raison(c.raison)[0] in by_id for _, c in cmds)  # every command is traced
    assert messages(bus, "etat")  # the emulated actuator node confirmed the commands
    assert any(d.regle.id == "securite.cuve_vide" for d in decisions)
    assert sim.act_nodes["z2"].level("z2", "pompe_nutri") == 0.0  # pumps stopped on the empty tank
    t = sim.models["z1"].t
    assert 10 < t < 35


def test_failing_rule_does_not_stop_the_other_zones(monkeypatch):
    """docs/18 C2: the tick goes on, the safety of the failing zone still runs, an alert is
    published after 3 failures in a row, and its open alerts are not closed by the error."""
    ctl, _ = controller()
    evaluate = ctl.rules.evaluate

    def broken(ctx):
        if ctx.zone == "z1":
            raise ZeroDivisionError("règle cassée")
        return evaluate(ctx)

    feed(ctl.state, "z1", "temperature", 36.0, NOON)
    set_actuator(ctl.state, "z1", "chauffage", "on", NOON)
    feed(ctl.state, "z2", "niveau_cuve", 80, NOON, node="esp32-03")
    monkeypatch.setattr(ctl.rules, "evaluate", broken)
    out = ctl.tick(NOON)
    cmds = {t: m.action for t, m in out if "/cmd/" in t}
    assert cmds["serre/z1/cmd/chauffage"] == "off"  # safety of the broken zone
    assert cmds["serre/z2/cmd/pompe_nutri"] == "on"  # the other zone is regulated
    assert ctl.tick_ok and ctl.erreurs == {"z1": 1}

    def errors(out):
        return [m for _, m in out if getattr(m, "source", "") == "controleur.erreur"]

    assert errors(ctl.tick(NOON + minutes(0.2))) == []
    (alert,) = errors(ctl.tick(NOON + minutes(0.4)))
    assert alert.niveau == "critique" and "z1" in alert.message
    assert errors(ctl.tick(NOON + minutes(0.6))) == []  # once
    monkeypatch.setattr(ctl.rules, "evaluate", evaluate)
    (end,) = errors(ctl.tick(NOON + minutes(0.8)))
    assert end.niveau == "info" and ctl.erreurs == {}


def test_tick_not_ok_when_every_zone_fails(monkeypatch):
    ctl, _ = controller()
    monkeypatch.setattr(ctl.rules, "evaluate", lambda ctx: 1 / 0)
    ctl.tick(NOON)
    assert not ctl.tick_ok  # no watchdog: systemd restarts the service


def test_heating_is_bounded_and_renewed():
    ctl, _ = controller()

    def heat(at):
        feed(ctl.state, "z1", "temperature", 15.0, at)
        return [m for t, m in ctl.tick(at) if t == "serre/z1/cmd/chauffage"]

    (cmd,) = heat(NOON)
    assert cmd.action == "on" and cmd.duree_s == 7200
    set_actuator(ctl.state, "z1", "chauffage", "on", NOON)
    assert ctl.state.zone("z1").owner["chauffage"] == "climat.temperature.chauffage"
    assert heat(NOON + minutes(59)) == []
    (cmd,) = heat(NOON + minutes(60))  # renewed before the deadline of the node
    assert cmd.action == "on" and cmd.duree_s == 7200
    assert heat(NOON + minutes(61)) == []


def test_mildew_decision_is_attached_to_the_running_ventilation():
    """docs/16 constat 2: the fan already runs for the humidity when the mildew is seen."""
    ctl, _ = controller()
    z = ctl.state.zone("z1")
    for i in range(13):
        at = NOON - minutes(60 - 5 * i)
        feed(ctl.state, "z1", "temperature", 24.0, at)
        feed(ctl.state, "z1", "humidite", 90.0, at)
    ctl.tick(NOON)
    set_actuator(ctl.state, "z1", "ventilo", "pwm", NOON, 100)
    assert z.owner["ventilo"] == "climat.humidite.ventilation"
    feed_captures(ctl.state, "z1", "tomate/maladie/mildiou", NOON - minutes(20))
    out = ctl.tick(NOON + minutes(1))
    (d,) = [m for t, m in out if t.endswith("/decision")
            and m.regle.id == "maladie.mildiou.ventilation"]  # fmt: skip
    assert any(a.startswith("maintien:ventilo") for a in d.actions)
    assert "climat.humidite.ventilation" in d.explication
    assert not [t for t, _ in out if t == "serre/z1/cmd/ventilo"]
    # The humidity rule may not stop the fan before the 15 min of the mildew rule.
    for m, stopped in ((8, False), (17, True)):
        at = NOON + minutes(m)
        feed(ctl.state, "z1", "temperature", 24.0, at)
        feed(ctl.state, "z1", "humidite", 50.0, at)
        cmds = [c.action for t, c in ctl.tick(at) if t == "serre/z1/cmd/ventilo"]
        assert cmds == (["off"] if stopped else [])


def test_node_clock_offset_is_alerted_once():
    """docs/18 M3: messages compared to the controller clock at reception; the simulator
    gives the controller its simulated clock, so its nodes are on time."""
    from edge.controller.state import GreenhouseState

    bus = LoopbackBus()
    state = GreenhouseState(clock=lambda: NOON)
    ctl = Controller(greenhouse(), LoopbackPublisher("pi-controller", bus), state=state)
    feed(ctl.state, "z1", "temperature", 20.0, NOON + minutes(2), node="esp32-01")
    sources = [a.source for t, a in ctl.tick(NOON) if t.endswith("/alerte")]
    assert sources.count("safety/securite.horloge_noeud") == 1
    assert not [t for t, _ in ctl.tick(NOON + minutes(0.2)) if t.endswith("/alerte")]

    bus = LoopbackBus()
    ctl = Controller(greenhouse(), LoopbackPublisher("pi-controller", bus))
    sim = Simulation(LoopbackPublisher("sim", bus), NOON, seed=1, controller=ctl)
    for _ in range(30):
        sim.step()
    assert ctl.state.clock() == sim.t and ctl.state.clock_offset
    assert all(abs(o) < 1 for o in ctl.state.clock_offset.values())
    alerts = [json.loads(p)["source"] for t, p in bus.log if t.endswith("/alerte")]
    assert "safety/securite.horloge_noeud" not in alerts


def test_mildew_ventilation_never_joins_a_fan_running_with_the_heating():
    """docs/24 P5, L5-c (decided 23/12/2026): on a humid summer night the humidity rule vents
    at critical HR while the heating runs; the mildew rule does not take that fan over, so
    the humidity rule stops it as soon as the HR is back under the critical level."""
    from .controller_utils import NIGHT

    ctl, _ = controller()
    z = ctl.state.zone("z1")
    start = NIGHT - minutes(11 * 60)
    for i in range(11 * 6 + 1):  # 11 h of wet leaves: the mildew conditions hold
        at = start + minutes(10 * i)
        feed(ctl.state, "z1", "temperature", 15.5, at)
        feed(ctl.state, "z1", "humidite", 96.0, at)
    for act, action, valeur, rid in (
        ("chauffage", "on", None, "climat.temperature.chauffage"),
        ("ventilo", "pwm", 100, "climat.humidite.ventilation"),
    ):
        set_actuator(ctl.state, "z1", act, action, NIGHT - minutes(20), valeur)
        z.owner[act] = rid
    out = ctl.tick(NIGHT)
    (d,) = [m for t, m in out if t == "serre/z1/decision"
            and m.regle.id == "maladie.mildiou.ventilation"]  # fmt: skip
    assert not [a for a in d.actions if "ventilo" in a] and "chauffage en marche" in d.explication
    assert "ventilo" not in z.co_owner
    assert not [t for t, _ in out if t == "serre/z1/cmd/ventilo"]
    at = NIGHT + minutes(1)
    feed(ctl.state, "z1", "temperature", 15.5, at)
    feed(ctl.state, "z1", "humidite", 88.0, at)
    cmds = [c.action for t, c in ctl.tick(at) if t == "serre/z1/cmd/ventilo"]
    assert cmds == ["off"]  # the humidity fan stops with the heating on

    # Attached while the heating was off, the mildew rule lets go when it starts again.
    z.co_owner["ventilo"] = ("maladie.mildiou.ventilation", at + minutes(15))
    z.rule_fired["maladie.mildiou.ventilation"] = at
    set_actuator(ctl.state, "z1", "ventilo", "pwm", at, 100)
    z.owner["ventilo"] = "climat.humidite.ventilation"
    at += minutes(3)  # past the pending "off" above
    feed(ctl.state, "z1", "temperature", 15.5, at)
    feed(ctl.state, "z1", "humidite", 88.0, at)
    cmds = [c.action for t, c in ctl.tick(at) if t == "serre/z1/cmd/ventilo"]
    assert cmds == ["off"] and "ventilo" not in z.co_owner


def test_refusal_traced_once_while_its_limit_lasts():
    """docs/24 P5, L5-d: with the tank empty for 2 h and a pH that hovers around its max (the
    dosing rule asks one tick, not the next), the refusal is one `bloquee_securite`, not
    one per request; refilled, it doses."""
    from .controller_utils import ctx

    ctl, _ = controller()
    hi = ctx(ctl.greenhouse, ctl.state, "z2", NOON).sp.ph[1]
    blocked, dosed = [], []
    for i in range(2 * 120 + 20):  # every 30 s
        at = NOON + minutes(i / 2)
        level = 2.0 if i < 240 else 80.0
        feed(ctl.state, "z2", "niveau_cuve", level, at, node="esp32-03")
        feed(ctl.state, "z2", "ph", hi + (0.03 if i % 2 else -0.03), at, node="esp32-03")
        for t, m in ctl.tick(at):
            if t == "serre/z2/decision" and m.regle.id == "ph.dosage":
                (blocked if m.statut == "bloquee_securite" else dosed).append(m)
            if t == "serre/z2/cmd/pompe_ph_down":
                set_actuator(ctl.state, "z2", "pompe_ph_down", "on", at)
    assert len(blocked) == 1 and "cuve" in blocked[0].explication
    assert dosed and dosed[0].ts >= NOON + minutes(120)


def test_attach_is_traced_and_the_overlap_counted_for_the_rule_holding_the_fan():
    """docs/24 P5, L5-e: a rule whose fan order is already satisfied (the fan runs for the
    humidity) publishes its `maintien:` decision even with nothing else to say, once per
    hold; the bus checker then gives the overlap with the heating to that rule, not to the
    humidity rule that started the fan."""
    from common.mqtt import Actuator, ActuatorState, encode
    from edge.controller.decisions import Order, Proposal, rule
    from sim.attendus import Bus, check_limits

    ctl, bus = controller()
    z = ctl.state.zone("z1")
    botrytis = "maladie.botrytis.chauffage_ventilation"

    def etat(act, action, at, valeur=None):
        set_actuator(ctl.state, "z1", act, action, at, valeur)
        s = ActuatorState(ts=at, action=action, valeur=valeur)
        bus.log.append((f"serre/z1/etat/{act}", encode(s)))

    def air(at):
        feed(ctl.state, "z1", "temperature", 24.0, at)
        feed(ctl.state, "z1", "humidite", 97.0, at)  # critical: the humidity fan stays on

    for i in range(13):
        air(NOON - minutes(60 - 5 * i))
    out = ctl.tick(NOON)
    assert [m.action for t, m in out if t == "serre/z1/cmd/ventilo"] == ["pwm"]
    etat("ventilo", "pwm", NOON, 100)
    assert z.owner["ventilo"] == "climat.humidite.ventilation"

    hold = Proposal(zone="z1", regle=rule(botrytis, 1), niveau=1, type="exceptionnelle",
                    explication="Botrytis : évacuer l'humidité",
                    orders=[Order(Actuator.VENTILO, "pwm", 100.0, 900.0, "Botrytis")])  # fmt: skip
    ctl.vision_rules.evaluate = lambda ctx: [hold] if ctx.zone == "z1" else []
    decisions = []
    for m in (2, 3, 4):
        air(NOON + minutes(m))
        out = ctl.tick(NOON + minutes(m))
        decisions += [d for t, d in out if t == "serre/z1/decision" and d.regle.id == botrytis]
        assert not [t for t, _ in out if t == "serre/z1/cmd/ventilo"]
    (d,) = decisions  # once per hold, not once per tick
    assert d.ts == NOON + minutes(2) and d.statut == "executee"
    assert d.actions == ["maintien:ventilo pwm 100 % 900 s (déjà en marche : "
                         "climat.humidite.ventilation)"]  # fmt: skip

    etat("chauffage", "on", NOON + minutes(5))  # inside the 15 min held by Botrytis
    etat("chauffage", "off", NOON + minutes(15))
    etat("ventilo", "off", NOON + minutes(20))
    b, fin = Bus.of(bus.log), NOON + minutes(30)
    held = [(s, e, r) for s, e, r in b.holders("z1", "ventilo", fin)]
    assert held == [
        (NOON, NOON + minutes(2), "climat.humidite.ventilation"),
        (NOON + minutes(2), NOON + minutes(17), botrytis),
        (NOON + minutes(17), NOON + minutes(20), "climat.humidite.ventilation"),
    ]
    e = {"zone": "z1", "jamais_ensemble": ["chauffage", "ventilo"]}
    assert check_limits({**e, "regle": "climat.humidite.ventilation"}, b, NOON, fin) is None
    assert "600 s" in check_limits({**e, "regle": botrytis}, b, NOON, fin)
