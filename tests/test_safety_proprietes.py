"""Properties of the safety level (docs/18 S5), checked with hypothesis on generated states.

- `safety.check`: an accepted "on" respects every hard limit of the zone state it was checked
  against, an adjusted order is only shortened, a refused one comes back unchanged, and
  checking an accepted order again changes nothing.
- `Controller._arbitrate`: an "on" never replaces a safety "off" of the same actuator, and that
  "off" is sent whenever the actuator is (or is about to be) on.
- A whole tick: no command "on" outside the limits, none against a safety "off".

The readings go through the real path (JSON payload, `GreenhouseState.on_message`), with
non-finite values and `erreur` qualities: a message the contract rejects is dropped, as the
controller does.
"""

import json
from datetime import timedelta
from unittest import mock

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from common.mqtt import (
    PHYSICAL_RANGE,
    Actuator,
    ActuatorState,
    Command,
    SensorType,
    encode,
    sensor_topic,
    state_topic,
)
from edge.controller import safety
from edge.controller.context import Ctx, make_ctx
from edge.controller.decisions import PRIORITY, Order, Proposal, rule
from edge.controller.service import PENDING_TIMEOUT, Controller
from edge.controller.state import GreenhouseState, Pending

from .controller_utils import NIGHT, NOON, UNITS, greenhouse

GH = greenhouse()  # read-only here: loaded once
LIM = GH.cfg.securite
H = GH.cfg.hysteresis.temperature
ZONES = [z.id for z in GH.cfg.zones]
DECLARED = [(z, a) for z in ZONES for a in Actuator if GH.cfg.actuator(z, a) is not None]
SETTINGS = dict(deadline=None, derandomize=True, database=None)

# Values on the limits, where an off-by-one in a comparison would show, and just beside.
EDGES = {
    SensorType.TEMPERATURE: [
        LIM.t_min,
        LIM.t_max,
        LIM.t_min + H,
        LIM.t_max - H,
        LIM.t_min - 0.1,
        LIM.t_max + 0.1,
        20.0,
    ],
    SensorType.NIVEAU_CUVE: [LIM.niveau_cuve_min, LIM.niveau_cuve_min - 0.5, 0.0, 50.0],
    SensorType.PRESENCE: [0.0, 0.0, 1.0, 2.0],
    SensorType.PH: [LIM.ph_min, LIM.ph_min - 0.1, LIM.ph_max, 6.0],
    SensorType.HUMIDITE: [40.0, 95.0],
    SensorType.LUX: [0.0, 20_000.0],
    SensorType.EC: [0.5, 2.0],
}
CHECKED = (SensorType.TEMPERATURE, SensorType.NIVEAU_CUVE, SensorType.PRESENCE, SensorType.PH)
NON_FINITE = [float("nan"), float("inf"), float("-inf")]
RULE_IDS = ["regle.a", "regle.b", "securite.t_max"]
# Arbitration: the heating (re-sent at half its duration), a PWM fan, a timed pump.
ARBITRATED = [Actuator.CHAUFFAGE, Actuator.VENTILO, Actuator.POMPE_NUTRI]


# --- strategies (built once: building them in every draw is what costs) ----------------


# Kinds of reading, weighted by repetition: mostly fresh and usable, where the limits apply.
KINDS = ["usable"] * 6 + ["stale", "erreur", "non_finite", None]


@st.composite
def _reading(draw, sensor):
    """(value, qualite, age in s) of one sensor, or None (never received). A usable value is
    inside the physical range (the node marks the others `erreur`), often on a limit; non-finite
    values too, that a non-conforming publisher could send."""
    kind = draw(st.sampled_from(KINDS))
    if kind is None:
        return None
    rng, muet = PHYSICAL_RANGE[sensor], LIM.capteur_muet_s
    value = draw(st.sampled_from([*EDGES[sensor], None]))  # None: anywhere in the range
    if value is None:
        value = draw(st.floats(rng.min, rng.max))
    qualite = draw(st.sampled_from(["ok", "suspect"]))
    age = draw(st.sampled_from([0.0, muet]) | st.floats(-30, muet))  # fresh up to `muet`
    if kind == "stale":
        age = draw(st.floats(muet + 1e-3, 10 * muet))
    elif kind == "erreur":
        value, qualite = draw(st.just(value) | st.floats()), "erreur"
    elif kind == "non_finite":
        value = draw(st.sampled_from(NON_FINITE))
        qualite = draw(st.sampled_from(["ok", "suspect", "erreur"]))
    return value, qualite, age


READINGS = {sensor: _reading(sensor) for sensor in EDGES}


def feed_raw(state: GreenhouseState, zone, sensor, reading, now):
    """Publish a reading as raw JSON (NaN and Infinity literals included); a payload the
    contract rejects is ignored, like `Controller.on_message` does."""
    if reading is None:
        return
    value, qualite, age = reading
    payload = {
        "ts": (now - timedelta(seconds=age)).isoformat(),
        "noeud": "esp32-01",
        "valeur": value,
        "unite": UNITS.get(sensor, ""),
        "qualite": qualite,
    }
    try:
        state.on_message(sensor_topic(zone, sensor), json.dumps(payload).encode())
    except ValueError:
        pass


ACTIONS = st.sampled_from(["on", "off", "pwm"])
VALEURS = st.none() | st.floats(0, 100)
# Durations around the `duree_max_s` of the pumps and the heating; "any": anywhere.
DUREES = st.sampled_from([None, 1.0, 10.0, 15.0, 120.0, 1800.0, 7200.0, 10_000.0, "any"])


# A zone state and an order as plain data, so that explicit cases can be added with
# `@example`: (readings by sensor, T° alert held from a previous tick, one pass of
# `watch_zone` before the check as in a tick, (action, valeur, duree_s) of the order).
SPECS = st.tuples(
    st.fixed_dictionaries({sensor: READINGS[sensor] for sensor in CHECKED}),
    st.sampled_from([None, None, "min", "max"]),
    st.booleans(),
    st.tuples(
        ACTIONS,
        VALEURS,
        DUREES.flatmap(lambda d: st.floats(0.1, 1e5) if d == "any" else st.just(d)),
    ),
)


def _fresh(**values):
    """Readings of every checked sensor, fresh and `ok`: one boundary case."""
    return {sensor: (v, "ok", 0.0) for sensor, v in values.items()}


# On each limit, where an off-by-one in a comparison shows, too long for any maximum, with
# a T° alert still held, and with unknown tank and presence: hypothesis alone rarely draws
# them all with a small budget.
ON_THE_LIMITS = [
    (_fresh(temperature=LIM.t_max, niveau_cuve=LIM.niveau_cuve_min - 0.5, presence=1.0,
            ph=6.0), None, False, ("on", None, 10_000.0)),
    (_fresh(temperature=LIM.t_min, niveau_cuve=LIM.niveau_cuve_min, presence=0.0,
            ph=LIM.ph_min), None, False, ("pwm", 50.0, 10_000.0)),
    (_fresh(temperature=20.0, niveau_cuve=50.0, presence=0.0, ph=LIM.ph_min - 0.1), None, False,
     ("on", None, 10_000.0)),
    (_fresh(temperature=20.0), "min", False, ("on", None, None)),
    (_fresh(temperature=20.0), "max", False, ("pwm", 50.0, 1.0)),
]  # fmt: skip


def build(zone, actuator, spec, now=NOON):
    """(context, order) of a spec, the readings going through the real path."""
    readings, held, watch, (action, valeur, duree_s) = spec
    state = GreenhouseState()
    for sensor, reading in readings.items():
        feed_raw(state, zone, sensor, reading, now)
    zs = state.zone(zone)
    zs.t_limite = held
    ctx = make_ctx(GH, zs, now)
    if watch:
        safety.watch_zone(ctx)
    return ctx, Order(actuator, action, valeur, duree_s)


# --- limits -----------------------------------------------------------------------------


def assert_within_limits(ctx: Ctx, order: Order):
    """The hard limits (docs/06 §4) an "on" sent to `order.actuator` must respect."""
    if not order.is_on:
        return
    a = order.actuator
    cfg = ctx.act(a)
    assert cfg is not None, f"{a} not declared in {ctx.zone}"
    max_s = cfg.marche_max_s
    t = ctx.value(SensorType.TEMPERATURE)
    if a.is_pump or a == Actuator.CHAUFFAGE:
        assert order.duree_s is not None
        assert max_s is None or order.duree_s <= max_s
    if a.is_pump and ctx.zcfg.cuve:
        level = ctx.value(SensorType.NIVEAU_CUVE)
        assert level is not None and level >= LIM.niveau_cuve_min
    if a == Actuator.POMPE_PH_DOWN:
        ph = ctx.value(SensorType.PH)
        assert ph is None or ph >= LIM.ph_min
    if a == Actuator.BRUMISATEUR:
        assert ctx.value(SensorType.PRESENCE) == 0
    if a == Actuator.CHAUFFAGE:
        assert t is not None and t < LIM.t_max and ctx.zs.t_limite != "max"
    if a == Actuator.VENTILO:
        assert t is None or (t > LIM.t_min and ctx.zs.t_limite != "min")


# Every actuator declared in every zone: each limit gets its share of examples.
ZONE_ACTUATORS = pytest.mark.parametrize("zone, actuator", DECLARED, ids=lambda x: str(x))


def on_the_limits(test):
    for spec in ON_THE_LIMITS:
        test = example(spec=spec)(test)
    return test


@ZONE_ACTUATORS
@settings(max_examples=40, **SETTINGS)
@given(spec=SPECS)
@on_the_limits
def test_an_accepted_order_respects_the_limits(zone, actuator, spec):
    ctx, order = build(zone, actuator, spec)
    v = safety.check(ctx, order)
    if not v.ok:
        assert v.order == order and v.limite.startswith("securite.")
        return
    assert_within_limits(ctx, v.order)
    # Only the duration may be adjusted, and only shortened (or bounded when missing).
    assert (v.order.actuator, v.order.action, v.order.valeur) == (
        order.actuator,
        order.action,
        order.valeur,
    )
    if order.duree_s is not None:
        assert v.order.duree_s <= order.duree_s
    if not order.is_on:
        assert v.order == order and v.limite is None  # "off" always passes, as it is


@ZONE_ACTUATORS
@settings(max_examples=5, **SETTINGS)
@given(spec=SPECS)
@on_the_limits
def test_checking_an_accepted_order_again_changes_nothing(zone, actuator, spec):
    ctx, order = build(zone, actuator, spec)
    v = safety.check(ctx, order)
    if v.ok:
        again = safety.check(ctx, v.order)
        assert again.ok and again.order == v.order and again.limite is None


def test_undeclared_actuators_are_refused():
    for zone in ZONES:
        for a in Actuator:
            if (zone, a) not in DECLARED:
                v = safety.check(make_ctx(GH, GreenhouseState().zone(zone), NOON), Order(a, "on"))
                assert not v.ok and v.limite == "securite.actionneur_inconnu"


def test_non_finite_readings_are_dropped():
    """A NaN temperature compares false with every limit: taken as a value, it let the
    heating on with no known T°. The contract refuses it: the reading is unknown."""
    for value in NON_FINITE:
        state = GreenhouseState()
        feed_raw(state, "z1", SensorType.TEMPERATURE, (value, "ok", 0.0), NOON)
        assert state.zone("z1").readings == {}
        ctx = make_ctx(GH, state.zone("z1"), NOON)
        v = safety.check(ctx, Order(Actuator.CHAUFFAGE, "on"))
        assert not v.ok and v.limite == "securite.chauffage_sans_sonde"


# --- arbitration ------------------------------------------------------------------------


# Situation of one actuator: reported state, unconfirmed command (and its age), owner,
# co-owner (rule, s until the end of its hold) and s since the last "on".
SITUATIONS = st.tuples(
    st.sampled_from([None, "off", "on", "pwm"]),
    st.none() | st.sampled_from(["off", "on", "pwm"]),
    st.sampled_from([0.0, 60.0, PENDING_TIMEOUT.total_seconds(), 600.0]),
    st.none() | st.sampled_from(RULE_IDS),
    st.none() | st.tuples(st.sampled_from(RULE_IDS), st.floats(-600, 600)),
    st.none() | st.floats(0, 10_000),
)


def apply_situation(state: GreenhouseState, zone, act, situation, now):
    s, pending, age, owner, co_owner, last_on = situation
    zs = state.zone(zone)
    if s is not None:
        valeur = 50.0 if s == "pwm" else None
        state.on_message(
            state_topic(zone, act), encode(ActuatorState(ts=now, action=s, valeur=valeur))
        )
    if pending is not None:
        valeur = 50.0 if pending == "pwm" else None
        zs.pending[act] = Pending(pending, valeur, now - timedelta(seconds=age))
    if owner is not None:
        zs.owner[act] = owner
    if co_owner is not None:
        zs.co_owner[act] = (co_owner[0], now + timedelta(seconds=co_owner[1]))
    if last_on is not None:
        zs.last_on[act] = now - timedelta(seconds=last_on)


ARB_ORDERS = st.builds(
    Order,
    actuator=st.sampled_from(ARBITRATED),
    action=st.sampled_from(["on", "off", "pwm"]),
    valeur=st.just(50.0),
    duree_s=st.none() | st.sampled_from([30.0, 600.0]),
)
PROPOSALS = st.builds(
    Proposal,
    zone=st.sampled_from(ZONES),
    regle=st.sampled_from(RULE_IDS).map(rule),
    niveau=st.sampled_from([0, 1, 2, 3]),
    type=st.sampled_from(list(PRIORITY)),
    explication=st.just("test"),
    orders=st.lists(ARB_ORDERS, min_size=1, max_size=3),
    validation=st.sampled_from([False, False, False, True]),
)


@st.composite
def arbitrations(draw):
    """Zone contexts with generated actuator situations, and proposals of every type on a
    few actuators (several on the same one, so that they compete)."""
    now = NOON
    state = GreenhouseState()
    for zone in ZONES:
        for act in ARBITRATED:
            apply_situation(state, zone, act, draw(SITUATIONS), now)
    ctxs = {z: make_ctx(GH, state.zone(z), now) for z in ZONES}
    return ctxs, draw(st.lists(PROPOSALS, min_size=1, max_size=8)), now


def safety_offs(proposals: list[Proposal]) -> set[tuple[str, str]]:
    """(zone, actuator) that a safety proposal, not waiting for the user, wants off."""
    return {
        (p.zone, o.actuator)
        for p in proposals
        if p.type == "securite" and not p.validation
        for o in p.orders
        if not o.is_on
    }


@settings(max_examples=100, **SETTINGS)
@given(arbitrations())
def test_arbitration_never_replaces_a_safety_off(case):
    ctxs, proposals, now = case
    before = {z: (dict(c.zs.actuators), dict(c.zs.pending)) for z, c in ctxs.items()}
    kept = Controller(GH)._arbitrate(ctxs, proposals, now)
    sent: dict[tuple[str, str], list[Order]] = {}
    for i, orders in kept.items():
        p = proposals[i]
        assert not p.validation  # nothing runs before the user answers
        for o in orders:
            assert o in p.orders
            sent.setdefault((p.zone, o.actuator), []).append(o)
    assert all(len(v) == 1 for v in sent.values())  # one order per actuator and tick
    for zone, act in safety_offs(proposals):
        orders = sent.get((zone, act), [])
        assert all(not o.is_on for o in orders), f"{zone}/{act}: on over a safety off"
        # The off goes out unless the actuator is off, or an off is already on its way.
        actuators, pending = before[zone]
        s, p = actuators.get(act), pending.get(act)
        fresh = p is not None and now - p.ts < PENDING_TIMEOUT
        running = (s is not None and s.action != "off") or (fresh and p.action != "off")
        if running and not (fresh and p.action == "off"):
            assert orders, f"{zone}/{act}: safety off not sent"


# --- whole tick -------------------------------------------------------------------------


@st.composite
def ticks(draw):
    """A controller with generated readings and actuator states in every zone."""
    now = draw(st.sampled_from([NOON, NIGHT]))
    ctl = Controller(GH)
    for zone in ZONES:
        for sensor in EDGES:
            feed_raw(ctl.state, zone, sensor, draw(READINGS[sensor]), now)
        for act in Actuator:
            if ctl.greenhouse.cfg.actuator(zone, act) is None:
                continue
            state, pending, age, *_ = draw(SITUATIONS)  # owners: the controller's own
            apply_situation(ctl.state, zone, act, (state, pending, age, None, None, None), now)
    return ctl, now


@settings(max_examples=50, suppress_health_check=[HealthCheck.too_slow], **SETTINGS)
@given(ticks())
def test_a_tick_sends_no_on_outside_the_limits_or_against_a_safety_off(case):
    ctl, now = case
    watched: list = []
    original = safety.watch_zone

    def watch_zone(ctx):
        out = original(ctx)
        watched.extend(out)
        return out

    with mock.patch.object(safety, "watch_zone", watch_zone):
        out = ctl.tick(now)
    offs = safety_offs(watched)
    for topic, msg in out:
        if not isinstance(msg, Command):
            continue
        _, zone, _, act = topic.split("/")
        order = Order(Actuator(act), msg.action, msg.valeur, msg.duree_s)
        if order.is_on:
            assert (zone, act) not in offs, f"{topic}: on over a safety off"
            assert_within_limits(make_ctx(GH, ctl.state.zone(zone), now), order)
