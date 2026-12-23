"""Level 0 safety (docs/06 §4): order checks and watch."""

import pytest

from common.mqtt import Actuator
from edge.controller import safety
from edge.controller.decisions import Order
from edge.controller.state import GreenhouseState

from .controller_utils import NOON, ctx, feed, greenhouse, minutes, set_actuator


@pytest.fixture
def gh():
    return greenhouse()


def check(gh, state, zone, order, now=NOON):
    return safety.check(ctx(gh, state, zone, now), order)


def test_pump_without_duration_or_too_long(gh):
    s = GreenhouseState()
    feed(s, "z2", "niveau_cuve", 80, NOON)
    v = check(gh, s, "z2", Order(Actuator.POMPE_PH_DOWN, "on"))
    assert not v.ok and v.limite == "securite.pompe_sans_duree"
    v = check(gh, s, "z2", Order(Actuator.POMPE_PH_DOWN, "on", duree_s=60))
    assert v.ok and v.order.duree_s == 10 and v.limite == "securite.duree_max"


def test_empty_or_unknown_tank_forbids_pumps(gh):
    s = GreenhouseState()
    order = Order(Actuator.POMPE_NUTRI, "on", duree_s=60)
    assert check(gh, s, "z2", order).limite == "securite.cuve_inconnue"
    feed(s, "z2", "niveau_cuve", 4, NOON)
    assert check(gh, s, "z2", order).limite == "securite.cuve_vide"
    assert check(gh, s, "z2", Order(Actuator.POMPE_NUTRI, "off")).ok  # off always allowed
    assert check(gh, s, "z1", Order(Actuator.POMPE_NUTRI, "on", duree_s=30)).ok  # z1: no tank
    feed(s, "z2", "niveau_cuve", 80, NOON - minutes(10))  # stale level = unknown
    assert check(gh, s, "z2", order).limite == "securite.cuve_inconnue"


def test_presence_temperature_ph_limits(gh):
    s = GreenhouseState()
    feed(s, "z1", "presence", 1, NOON)
    assert (
        check(gh, s, "z1", Order(Actuator.BRUMISATEUR, "on", duree_s=60)).limite
        == "securite.presence"
    )
    feed(s, "z1", "temperature", 36, NOON)
    assert check(gh, s, "z1", Order(Actuator.CHAUFFAGE, "on")).limite == "securite.t_max"
    feed(s, "z1", "temperature", 4, NOON)
    assert check(gh, s, "z1", Order(Actuator.VENTILO, "pwm", 100)).limite == "securite.t_min"
    feed(s, "z2", "niveau_cuve", 80, NOON)
    feed(s, "z2", "ph", 4.2, NOON)
    assert (
        check(gh, s, "z2", Order(Actuator.POMPE_PH_DOWN, "on", duree_s=2)).limite
        == "securite.ph_bas"
    )
    assert (
        check(gh, s, "z2", Order(Actuator.CHAUFFAGE, "on")).limite == "securite.actionneur_inconnu"
    )


def watch(gh, s, now=NOON):
    ctxs = {z.id: ctx(gh, s, z.id, now) for z in gh.cfg.zones}
    return {p.regle.id: p for p in safety.watch(s, ctxs)}


def test_watch_t_max_cuts_heating_and_alerts(gh):
    s = GreenhouseState()
    feed(s, "z1", "temperature", 36.5, NOON)
    set_actuator(s, "z1", "chauffage", "on", NOON)
    p = watch(gh, s)["securite.t_max"]
    assert p.niveau == 0 and p.type == "securite" and p.alerte.niveau == "critique"
    assert p.orders == [Order(Actuator.CHAUFFAGE, "off", texte="T° max")]


def test_watch_ph_tank_presence_muted_offline(gh):
    s = GreenhouseState()
    feed(s, "z2", "ph", 8.4, NOON, node="esp32-03")
    feed(s, "z2", "niveau_cuve", 3, NOON, node="esp32-03")
    set_actuator(s, "z2", "pompe_nutri", "on", NOON)
    feed(s, "z1", "presence", 2, NOON)
    set_actuator(s, "z1", "brumisateur", "on", NOON)
    feed(s, "z1", "humidite_sol", 50, NOON - minutes(6), node="esp32-02", emplacement="z1-A1")
    s.on_message("serre/esp32-02/status", b"offline")
    w = watch(gh, s)
    assert w["securite.ph"].alerte.niveau == "critique" and not w["securite.ph"].orders
    assert w["securite.cuve_vide"].orders == [Order(Actuator.POMPE_NUTRI, "off", texte="cuve vide")]
    assert w["securite.presence"].orders[0].actuator == Actuator.BRUMISATEUR
    assert "muet" in w["securite.capteur_muet"].alerte.message
    assert w["securite.noeud_offline"].zone == "z1"  # the zone the node publishes for


def test_offline_actuator_node_alerts_its_own_zone(gh):
    """An actuator node publishes no measure: its zone comes from serre.yaml (docs/18 O5)."""
    for node, zone in (("esp32-04", "z1"), ("esp32-06", "z2"), ("esp32-05", "z2")):
        s = GreenhouseState()
        s.on_message(f"serre/{node}/status", b"offline")
        assert watch(gh, s)["securite.noeud_offline"].zone == zone, node


def test_watch_frozen_sensor(gh):
    s = GreenhouseState()
    for i in range(40):
        feed(s, "z1", "temperature", 21.7, NOON - minutes(40 - i))
    assert "securite.capteur_fige" in watch(gh, s)
    feed(s, "z1", "temperature", 21.8, NOON)
    assert "securite.capteur_fige" not in watch(gh, s)


def test_heating_is_always_bounded_and_needs_a_temperature(gh):
    s = GreenhouseState()
    order = Order(Actuator.CHAUFFAGE, "on")
    assert check(gh, s, "z1", order).limite == "securite.chauffage_sans_sonde"
    feed(s, "z1", "temperature", 12, NOON)
    v = check(gh, s, "z1", order)
    assert v.ok and v.order.duree_s == 7200 and v.note is None
    v = check(gh, s, "z1", Order(Actuator.CHAUFFAGE, "on", duree_s=20_000))
    assert v.ok and v.order.duree_s == 7200 and v.limite == "securite.duree_max"


def test_heating_cut_when_the_temperature_is_muted(gh):
    """docs/18 C1: heating on, last temperature 6 min old → safety "off"."""
    rid = "securite.chauffage_sans_sonde"
    s = GreenhouseState()
    feed(s, "z1", "temperature", 12, NOON - minutes(6))
    assert rid not in watch(gh, s)  # heating off: nothing to cut
    set_actuator(s, "z1", "chauffage", "on", NOON - minutes(10))
    p = watch(gh, s)[rid]
    assert p.orders == [Order(Actuator.CHAUFFAGE, "off", texte="T° non mesurée")]
    assert p.type == "securite" and p.alerte.niveau == "critique"
    set_actuator(s, "z1", "chauffage", "off", NOON)
    assert rid in watch(gh, s, NOON + minutes(1))  # the alert holds until the probe is back
    feed(s, "z1", "temperature", 12, NOON + minutes(2))
    assert rid not in watch(gh, s, NOON + minutes(2))


def test_heating_kept_at_start_until_the_first_reading_is_late(gh):
    """Controller restarted while heating: the retained state comes before any reading."""
    rid = "securite.chauffage_sans_sonde"
    s = GreenhouseState()
    set_actuator(s, "z1", "chauffage", "on", NOON - minutes(60))
    assert rid not in watch(gh, s, NOON)
    assert rid not in watch(gh, s, NOON + minutes(4))
    assert rid in watch(gh, s, NOON + minutes(6))


def test_erroneous_readings_do_not_count_as_a_temperature(gh):
    s = GreenhouseState()
    set_actuator(s, "z1", "chauffage", "on", NOON - minutes(20))
    feed(s, "z1", "temperature", 12, NOON - minutes(7))
    for i in range(7):
        feed(s, "z1", "temperature", 85.1, NOON - minutes(6 - i), qualite="erreur")
    assert "securite.chauffage_sans_sonde" in watch(gh, s)


def test_unknown_presence_forbids_misting(gh):
    """docs/18 C6: no fresh presence reading → no misting, as for an unknown tank."""
    s = GreenhouseState()
    order = Order(Actuator.BRUMISATEUR, "on", duree_s=60)
    assert check(gh, s, "z1", order).limite == "securite.presence_inconnue"
    feed(s, "z1", "presence", 0, NOON - minutes(6))  # stale = unknown
    assert check(gh, s, "z1", order).limite == "securite.presence_inconnue"
    feed(s, "z1", "presence", 0, NOON)
    assert check(gh, s, "z1", order).ok
    feed(s, "z1", "presence", 0, NOON, qualite="erreur")
    assert check(gh, s, "z1", order).limite == "securite.presence_inconnue"
    assert check(gh, s, "z1", Order(Actuator.BRUMISATEUR, "off")).ok


def test_unknown_temperature_forbids_heating_until_it_is_back(gh):
    """docs/18 C6: stale or erroneous T° → heating refused, allowed again once measured."""
    s = GreenhouseState()
    order = Order(Actuator.CHAUFFAGE, "on")
    feed(s, "z1", "temperature", 12, NOON - minutes(6))
    assert check(gh, s, "z1", order).limite == "securite.chauffage_sans_sonde"
    feed(s, "z1", "temperature", 85.1, NOON, qualite="erreur")
    assert check(gh, s, "z1", order).limite == "securite.chauffage_sans_sonde"
    feed(s, "z1", "temperature", 12, NOON)
    assert check(gh, s, "z1", order).ok


def test_declared_sensor_never_received_warns_after_10_min(gh):
    """docs/18 C6: the declared sensors are watched, not only the received ones."""
    rid = "securite.capteur_absent"
    s = GreenhouseState()
    assert rid not in watch(gh, s, NOON)  # start of the controller
    assert rid not in watch(gh, s, NOON + minutes(10))
    ctxs = {z.id: ctx(gh, s, z.id, NOON + minutes(11)) for z in gh.cfg.zones}
    alerts = {p.alerte.key: p.alerte for p in safety.watch(s, ctxs) if p.regle.id == rid}
    assert alerts["z1/securite.capteur_absent/humidite_sol/z1-A2"].niveau == "warning"
    assert "jamais reçu" in alerts["z2/securite.capteur_absent/niveau_cuve/"].message
    declared = {(c.zone, m, c.emplacement) for c in gh.cfg.capteurs for m in c.mesures}
    assert len(alerts) == len(declared)
    feed(s, "z1", "humidite_sol", 40, NOON + minutes(11), node="esp32-02", emplacement="z1-A2")
    ctxs = {z.id: ctx(gh, s, z.id, NOON + minutes(12)) for z in gh.cfg.zones}
    keys = {p.alerte.key for p in safety.watch(s, ctxs) if p.regle.id == rid}
    assert "z1/securite.capteur_absent/humidite_sol/z1-A2" not in keys
    assert "z1/securite.capteur_absent/humidite_sol/z1-A1" in keys


def test_node_clock_offset_alerts_beyond_30_s(gh):
    """docs/18 M3: the node clock (ts of its messages) against the controller's."""
    rid = "securite.horloge_noeud"
    received = NOON
    s = GreenhouseState(clock=lambda: received)
    feed(s, "z1", "temperature", 20, NOON + minutes(0.4), node="esp32-01")  # 24 s ahead
    assert rid not in watch(gh, s)
    feed(s, "z1", "temperature", 20, NOON + minutes(1), node="esp32-01")
    p = watch(gh, s)[rid]
    assert p.zone == "z1" and p.alerte.niveau == "warning"
    assert p.alerte.message == "z1 : horloge du nœud esp32-01 en avance de 60 s sur le contrôleur"
    feed(s, "z1", "temperature", 20, NOON - minutes(1), node="esp32-01")
    assert "en retard de 60 s" in watch(gh, s)[rid].alerte.message
    feed(s, "z1", "temperature", 20, NOON, node="esp32-01")
    assert rid not in watch(gh, s)


def test_actuator_node_clock_from_its_states(gh):
    """An actuator node publishes only `etat/` (retained): an old one is not a late clock,
    an `etat/` from the future is a node ahead, which would refuse every command."""
    rid = "securite.horloge_noeud"
    s = GreenhouseState(clock=lambda: NOON)
    set_actuator(s, "z2", "ventilo", "off", NOON - minutes(600))  # retained, hours old
    assert rid not in watch(gh, s)
    set_actuator(s, "z2", "ventilo", "pwm", NOON + minutes(2), 50)
    p = watch(gh, s)[rid]
    assert p.zone == "z2" and "esp32-06 en avance de 120 s" in p.alerte.message
    set_actuator(s, "z2", "ventilo", "off", NOON)
    assert rid not in watch(gh, s)


def test_no_clock_no_comparison(gh):
    s = GreenhouseState()  # tests and tools: no receive clock
    feed(s, "z1", "temperature", 20, NOON + minutes(10))
    assert "securite.horloge_noeud" not in watch(gh, s)


def test_temperature_alerts_are_held_until_back_inside_by_the_hysteresis(gh):
    """One alert per frost or heat episode, not one per crossing of a noisy reading (S4)."""
    s = GreenhouseState()
    for t, held in ((4.8, True), (5.4, True), (4.9, True), (6.1, False), (5.5, False)):
        feed(s, "z1", "temperature", t, NOON)
        p = watch(gh, s).get("securite.t_min")
        assert (p is not None) == held, t
        if held:
            assert p.regle.version == 2 and p.orders[0].actuator == Actuator.VENTILO
    assert watch(gh, s).get("securite.t_max") is None
    for t, held in ((35.3, True), (34.6, True), (33.9, False), (34.6, False)):
        feed(s, "z1", "temperature", t, NOON)
        assert ("securite.t_max" in watch(gh, s)) == held, t


def test_orders_are_refused_while_a_temperature_alert_is_held(gh):
    """`check` follows the alert held by `watch`: a validated ventilation is not started at
    5.5 °C after a frost, only to be cut by the next tick (S4)."""
    s = GreenhouseState()
    vent = Order(Actuator.VENTILO, "pwm", 100)
    feed(s, "z1", "temperature", 5.5, NOON)
    watch(gh, s)
    assert check(gh, s, "z1", vent).ok  # no frost before: not held
    for t, held in ((4.8, True), (5.5, True), (6.1, False)):
        feed(s, "z1", "temperature", t, NOON)
        watch(gh, s)
        v = check(gh, s, "z1", vent)
        assert v.ok != held, t
        if t == 5.5:
            assert v.limite == "securite.t_min" and "pas encore au-dessus de 6" in v.note
    heat = Order(Actuator.CHAUFFAGE, "on")
    for t, held in ((35.2, True), (34.5, True), (33.9, False)):
        feed(s, "z1", "temperature", t, NOON)
        watch(gh, s)
        v = check(gh, s, "z1", heat)
        assert v.ok != held, t
        if t == 34.5:
            assert v.limite == "securite.t_max" and "pas encore sous 34" in v.note


# --- heating without effect (docs/18 S4) -------------------------------------------------

SANS_EFFET = "securite.chauffage_sans_effet"


def heated_zone(s, temps, start=NOON, every=1.0):
    """T° readings of z1, one per minute from `start` (day: min 21 °C); time of the last one."""
    for i, t in enumerate(temps):
        feed(s, "z1", "temperature", t, start + minutes(i * every))
    return start + minutes((len(temps) - 1) * every)


def test_heating_without_effect_alerts_until_the_temperature_is_back(gh):
    s = GreenhouseState()
    set_actuator(s, "z1", "chauffage", "on", NOON)
    noise = [0.1, -0.1]
    now = heated_zone(s, [17 + noise[i % 2] for i in range(15)])
    assert SANS_EFFET not in watch(gh, s, now)  # on for 14 min only
    now = heated_zone(s, [17.0, 16.9], now + minutes(1))
    p = watch(gh, s, now)[SANS_EFFET]
    assert p.alerte.niveau == "warning" and p.orders == []  # the heating stays requested
    assert "16,9 °C sous le min de 21,0 °C" in p.explication
    assert p.preuves.capteurs[0].seuil == 21
    # Held while it warms up again, while the heating is off and while the T° is muted.
    now = heated_zone(s, [18, 19, 20.5], now + minutes(1))
    set_actuator(s, "z1", "chauffage", "off", now)
    assert SANS_EFFET in watch(gh, s, now)
    assert "non mesurée" in watch(gh, s, now + minutes(10))[SANS_EFFET].explication
    feed(s, "z1", "temperature", 21.0, now + minutes(11))
    assert SANS_EFFET not in watch(gh, s, now + minutes(11))
    assert not s.zone("z1").heating_no_effect


@pytest.mark.parametrize(
    "case, temps",
    [
        ("warms up", [15 + 0.1 * i for i in range(21)]),
        ("inside the hysteresis", [20.2] * 21),
        ("no measure at the start of the window", [None] * 15 + [17.0] * 6),
    ],
)
def test_no_alert_without_a_proven_failure(gh, case, temps):
    s = GreenhouseState()
    set_actuator(s, "z1", "chauffage", "on", NOON)
    for i, t in enumerate(temps):
        if t is not None:
            feed(s, "z1", "temperature", t, NOON + minutes(i))
    assert SANS_EFFET not in watch(gh, s, NOON + minutes(20)), case


def test_heating_run_starts_after_the_last_stop_and_goes_through_renewals(gh):
    s = GreenhouseState()
    zs = s.zone("z1")
    assert zs.running_since("chauffage") is None
    set_actuator(s, "z1", "chauffage", "on", NOON)
    set_actuator(s, "z1", "chauffage", "off", NOON + minutes(5))
    assert zs.running_since("chauffage") is None
    set_actuator(s, "z1", "chauffage", "on", NOON + minutes(10))
    set_actuator(s, "z1", "chauffage", "on", NOON + minutes(20))  # renewed
    assert zs.running_since("chauffage") == NOON + minutes(10)
    now = heated_zone(s, [17.0] * 25)
    assert SANS_EFFET not in watch(gh, s, now)  # 14 min in this run
    feed(s, "z1", "temperature", 17.0, now + minutes(1))
    assert SANS_EFFET in watch(gh, s, now + minutes(1))


def test_no_heating_alert_in_a_zone_without_heating(gh):
    s = GreenhouseState()
    set_actuator(s, "z2", "chauffage", "on", NOON)
    for i in range(21):
        feed(s, "z2", "temperature", 8.0, NOON + minutes(i), node="esp32-05")
    assert SANS_EFFET not in watch(gh, s, NOON + minutes(20))


def test_heating_not_judged_while_the_fan_cools_the_zone(gh):
    """Mildew or critical humidity: the fan runs with the heating on, the zone stays cold."""
    s = GreenhouseState()
    set_actuator(s, "z1", "chauffage", "on", NOON)
    set_actuator(s, "z1", "ventilo", "pwm", NOON, 100)
    now = heated_zone(s, [17.0] * 31)
    assert SANS_EFFET not in watch(gh, s, now)
    set_actuator(s, "z1", "ventilo", "off", now)
    now = heated_zone(s, [17.0] * 14, now + minutes(1))
    assert SANS_EFFET not in watch(gh, s, now)  # fan off for 14 min
    feed(s, "z1", "temperature", 17.0, now + minutes(1))
    assert SANS_EFFET in watch(gh, s, now + minutes(1))


# --- missing irrigation (docs/22 L15) ------------------------------------------------------

ABSENTE = "securite.irrigation_absente"


def soil(s, a1, a2, now):
    for emp, v in (("z1-A1", a1), ("z1-A2", a2)):
        if v is not None:
            feed(s, "z1", "humidite_sol", v, now, node="esp32-02", emplacement=emp)


def test_nft_without_pump_cycles_is_critical(gh):
    s = GreenhouseState()
    assert ABSENTE not in watch(gh, s, NOON)
    assert ABSENTE not in watch(gh, s, NOON + minutes(89))
    p = watch(gh, s, NOON + minutes(90))[ABSENTE]  # 3 cycles of 30 min
    assert p.zone == "z2" and p.alerte.niveau == "critique" and p.orders == []
    assert "depuis 1,5 h (cycles de circulation attendus)" in p.explication
    # The pump runs between two ticks: the alert ends, the count starts again.
    set_actuator(s, "z2", "pompe_nutri", "on", NOON + minutes(95))
    set_actuator(s, "z2", "pompe_nutri", "off", NOON + minutes(96))
    assert ABSENTE not in watch(gh, s, NOON + minutes(100))
    assert ABSENTE not in watch(gh, s, NOON + minutes(189))
    assert ABSENTE in watch(gh, s, NOON + minutes(190))


def z1_alert(gh, s, now):
    ps = safety.watch_zone(ctx(gh, s, "z1", now))
    return next((p for p in ps if p.regle.id == ABSENTE), None)


def test_dry_soil_never_watered_alerts_after_three_missed_waterings(gh):
    s = GreenhouseState()
    for m in range(0, 180, 4):  # tomato dry (min 60 %), basil moist
        soil(s, 40, 70, NOON + minutes(m))
        assert z1_alert(gh, s, NOON + minutes(m)) is None
    soil(s, 40, 70, NOON + minutes(180))
    p = z1_alert(gh, s, NOON + minutes(180))
    assert p.alerte.niveau == "warning" and "sol sec en z1-A1" in p.explication
    assert [c.emplacement for c in p.preuves.capteurs] == ["z1-A1"]
    soil(s, 75, 70, NOON + minutes(184))  # moist again (watered by hand): nothing is due
    assert z1_alert(gh, s, NOON + minutes(184)) is None
    assert s.zone("z1").irrigation_due == {}


def test_moist_soil_needs_no_watering_but_a_muted_probe_does(gh):
    s = GreenhouseState()
    for m in range(0, 24 * 60, 4):
        soil(s, 75, 70, NOON + minutes(m))
        assert z1_alert(gh, s, NOON + minutes(m)) is None
    mute = NOON + minutes(24 * 60)
    for m in range(0, 13 * 60, 4):  # the probe of the basil goes silent
        soil(s, 75, None, mute + minutes(m))
        p = z1_alert(gh, s, mute + minutes(m))
        assert (p is not None) == (m > 12 * 60 + 1), m
    assert "sonde de sol muette en z1-A2" in p.explication


def test_deep_water_culture_has_no_cycles_to_miss(gh):
    zone = gh.cfg.zone("z2")
    e = zone.emplacements[0].model_copy(update={"mode_culture": "hydro_dwc"})
    zone = zone.model_copy(update={"emplacements": [e]})
    assert not zone.cycles and gh.cfg.zone("z2").cycles and not gh.cfg.zone("z1").cycles


def test_jump_is_held_until_confirmed_and_alerted():
    """docs/24 P5, L5-a: a T° 21 → 61 → 21 °C is never used by the rules and opens an
    alert naming the sensor; a real rise, confirmed by the next reading, passes then."""
    from edge.controller.service import Controller

    ctl = Controller(greenhouse())
    set_actuator(ctl.state, "z1", "ventilo", "off", NOON)
    z = ctl.state.zone("z1")

    def step(value, s):
        at = NOON + minutes(s / 60)
        feed(ctl.state, "z1", "temperature", value, at)
        return ctl.tick(at)

    step(21.0, 0)
    out = step(61.0, 30)
    assert z.value("temperature") == 21.0  # held: the rules still see 21 °C
    assert not [t for t, _ in out if t == "serre/z1/cmd/ventilo"]
    (alert,) = [m for t, m in out if t.endswith("/alerte") and "incohérente" in m.message]
    assert alert.message.startswith("z1 : capteur temperature de esp32-01 valeur incohérente")
    (d,) = [m for t, m in out if t.endswith("/decision")
            and m.regle.id == "securite.capteur_saut"]  # fmt: skip
    assert d.preuves.capteurs[0].valeur == 61.0  # the evidence keeps the held reading
    out = step(21.0, 60)
    assert z.value("temperature") == 21.0
    assert 61.0 not in z.recent("temperature", NOON + minutes(1), minutes(5))
    assert not [t for t, _ in out if t == "serre/z1/cmd/ventilo"]

    out = step(29.0, 90)  # a real rise beyond the 5 °C of `saut_max`: held once …
    assert not [t for t, _ in out if t == "serre/z1/cmd/ventilo"]
    out = step(29.2, 120)  # … and confirmed by the next reading
    assert z.value("temperature") == 29.2
    assert [t for t, _ in out if t == "serre/z1/cmd/ventilo"]
    end = [m for t, m in ctl.tick(NOON + minutes(13)) if t.endswith("/alerte")]
    assert any("de nouveau cohérent" in a.message for a in end)


def test_value_stuck_at_a_range_bound_is_saturated_not_frozen(gh):
    """docs/24 P5, L5-b: an HR at 100 % (the bound of its range) for 40 min is « saturé »,
    an info; a T° constant at 21.3 °C is still a frozen sensor."""
    s = GreenhouseState()
    for i in range(80):
        feed(s, "z1", "humidite", 100.0, NOON - minutes(40 - i / 2))
        feed(s, "z1", "temperature", 21.3, NOON - minutes(40 - i / 2))
    w = {}
    ctxs = {z.id: ctx(gh, s, z.id, NOON) for z in gh.cfg.zones}
    for p in safety.watch(s, ctxs):
        w.setdefault(p.regle.id, []).append(p)
    (sat,) = w["securite.capteur_sature"]
    assert sat.alerte.niveau == "info" and "humidite de esp32-01 saturé à 100" in sat.alerte.message
    assert "figé" not in sat.alerte.message
    (frozen,) = w["securite.capteur_fige"]
    assert "temperature de esp32-01 figé à 21.3" in frozen.alerte.message


def test_co2_stuck_at_400_ppm_is_frozen_inside_the_scd41_range(gh):
    """docs/24 P5 (23/12): the CO₂ range is the output range of the SCD41, 0–40 000 ppm.
    400 ppm is an ordinary reading: stuck there for 40 min, the sensor is frozen; only
    the bounds of that range are « saturé »."""
    from common.mqtt import PHYSICAL_RANGE, quality

    assert (PHYSICAL_RANGE["co2"].min, PHYSICAL_RANGE["co2"].max) == (0, 40000)
    assert quality("co2", 380.0) == "ok" and quality("co2", 6000.0) == "ok"
    s = GreenhouseState()
    for i in range(80):
        feed(s, "z1", "co2", 400.0, NOON - minutes(40 - i / 2))
    ids = watch(gh, s)
    assert "securite.capteur_sature" not in ids
    assert "co2 de esp32-01 figé à 400" in ids["securite.capteur_fige"].alerte.message
