"""Level 0, hard limits always active (docs/06 §4) — independent of the rules above.

- `check()`: every order goes through it before being published. Pumps must be bounded in
  time (`duree_s` <= `duree_max_s`, longer orders are shortened), no pump with an empty or
  unknown tank, no misting while somebody is in the greenhouse or while presence is unknown
  (no fresh reading, or no radar in the zone), no heating above T max or without a fresh
  temperature (docs/18 C6: until C1 sees one again), always bounded in time, no ventilation
  below T min (both T° limits held as long as the alert of `watch` is open), no pH- dosing
  below pH min.
- `watch()`: proposals of the safety level itself — heating off above T max or when the
  temperature is muted (`capteur_muet_s`), ventilation off below T min (both alerts held
  until the T° is back `hysteresis.temperature` inside the limit: one alert, not one per
  crossing of a noisy reading, docs/18 S4), pumps off on an
  empty tank, misting off on presence, alerts on a heating that runs without warming the
  zone (`chauffage_effet_s`, docs/18 S4: broken or undersized), on a zone whose watering is
  due and never seen (`irrigation_manquee`, `irrigation_sonde_h`, docs/22 L15), on pH out of
  [4.5, 8], on a muted sensor (no reading for 5 min), on a declared sensor never received
  `capteur_absent_s` after the start (docs/18 C6), on a frozen one (same value for 30 min;
  at a bound of its physical range it is "saturé", an info, docs/24 P5 L5-b),
  on a jump held by the filter of `state.py` (docs/24 P5, L5-a), on an offline node and on
  a node clock more than `horloge_ecart_max_s` away from the controller's (docs/18 M3: the
  nodes refuse a command older than 60 s, a node ahead would refuse them all).

The ESP32 firmware enforces its own limits (pump deadline, local empty-tank switch,
degraded mode): this module never replaces them.
"""

from dataclasses import dataclass, replace
from datetime import timedelta

from common.mqtt import PHYSICAL_RANGE, Actuator, Preuves, SensorType

from .context import Ctx
from .decisions import AlertSpec, Order, Proposal, evidence, fmt, rule
from .irrigation import soil_water
from .state import GreenhouseState

SOURCE = "safety"
IRRIGATION_MIN_S = 1800.0  # shortest delay of `_missing_irrigation` (pump without delai_min_s)
# Noisy measurements: an identical value for `capteur_fige_s` means a frozen sensor.
FROZEN_CHECK = (
    SensorType.TEMPERATURE,
    SensorType.TEMPERATURE_EXT,
    SensorType.HUMIDITE,
    SensorType.PRESSION,
    SensorType.CO2,
    SensorType.PH,
    SensorType.EC,
)


@dataclass(frozen=True)
class Verdict:
    ok: bool
    order: Order
    limite: str | None = None  # id of the limit that refused or adjusted the order
    note: str | None = None


def check(ctx: Ctx, order: Order) -> Verdict:
    """Refuse or adjust one order. "off" is always allowed."""
    if not order.is_on:
        return Verdict(True, order)
    a = order.actuator
    cfg = ctx.act(a)
    if cfg is None:
        return Verdict(
            False, order, "securite.actionneur_inconnu", f"{a} non déclaré dans {ctx.zone}"
        )
    lim = ctx.gh.cfg.securite
    t = ctx.value(SensorType.TEMPERATURE)

    if a.is_pump:
        if order.duree_s is None:
            return Verdict(False, order, "securite.pompe_sans_duree", f"{a} sans duree_s")
        if ctx.zcfg.cuve:
            level = ctx.value(SensorType.NIVEAU_CUVE)
            if level is None:
                return Verdict(False, order, "securite.cuve_inconnue", "niveau de cuve inconnu")
            if level < lim.niveau_cuve_min:
                return Verdict(
                    False,
                    order,
                    "securite.cuve_vide",
                    f"cuve à {fmt(level, 0)} % < {fmt(lim.niveau_cuve_min, 0)} %",
                )
        if a == Actuator.POMPE_PH_DOWN:
            ph = ctx.value(SensorType.PH)
            if ph is not None and ph < lim.ph_min:
                return Verdict(False, order, "securite.ph_bas", f"pH {fmt(ph, 2)} < {lim.ph_min}")
    if a == Actuator.BRUMISATEUR:
        presence = ctx.value(SensorType.PRESENCE)
        if presence is None:  # like the tank: unknown is refused
            return Verdict(False, order, "securite.presence_inconnue", "présence inconnue")
        if presence > 0:
            return Verdict(False, order, "securite.presence", "présence dans la serre")
    if a == Actuator.CHAUFFAGE and t is None:
        return Verdict(False, order, "securite.chauffage_sans_sonde", "T° de la zone inconnue")
    h, held = ctx.gh.cfg.hysteresis.temperature, ctx.zs.t_limite  # set by `watch_zone`
    if a == Actuator.CHAUFFAGE and (t >= lim.t_max or held == "max"):
        note = f"T° {fmt(t)} °C ≥ {lim.t_max:g} °C"
        if t < lim.t_max:  # the alert of `watch_zone` is still open: same limit
            note = f"T° {fmt(t)} °C, pas encore sous {fmt(lim.t_max - h)} °C"
        return Verdict(False, order, "securite.t_max", note)
    if a == Actuator.VENTILO and t is not None and (t <= lim.t_min or held == "min"):
        note = f"T° {fmt(t)} °C ≤ {lim.t_min:g} °C"
        if t > lim.t_min:
            note = f"T° {fmt(t)} °C, pas encore au-dessus de {fmt(lim.t_min + h)} °C"
        return Verdict(False, order, "securite.t_min", note)
    max_s = cfg.marche_max_s
    if a == Actuator.CHAUFFAGE and order.duree_s is None:  # bounded without a note: normal
        return Verdict(True, replace(order, duree_s=max_s))
    if (a.is_pump or a == Actuator.CHAUFFAGE) and max_s is not None and order.duree_s > max_s:
        return Verdict(
            True,
            replace(order, duree_s=max_s),
            "securite.duree_max",
            f"durée ramenée à {max_s:g} s",
        )
    return Verdict(True, order)


def _safety(
    ctx: Ctx, rule_id: str, explication: str, orders=(), alerte=None, capteurs=(), version=1
):
    return Proposal(
        zone=ctx.zone,
        regle=rule(rule_id, version),
        niveau=0,
        type="securite",
        origine=SOURCE,
        explication=explication,
        orders=[o for o in orders if ctx.act(o.actuator)],
        alerte=alerte,
        preuves=Preuves(capteurs=list(capteurs)),
    )


def _heating_without_probe(ctx: Ctx) -> list[Proposal]:
    """Heating on and no usable temperature for `capteur_muet_s`: cut it (docs/18 C1). The
    alert stays open until the temperature is back."""
    zs, lim = ctx.zs, ctx.gh.cfg.securite
    if zs.first_tick is None:
        zs.first_tick = ctx.now
    since = zs.last_usable(SensorType.TEMPERATURE) or zs.first_tick
    age = (ctx.now - since).total_seconds()
    if age <= lim.capteur_muet_s:
        zs.heating_cut = False
        return []
    if not (zs.heating_cut or zs.actuator_on(Actuator.CHAUFFAGE)):
        return []
    zs.heating_cut = True
    msg = "T° non mesurée, chauffage coupé"
    return [
        _safety(
            ctx,
            "securite.chauffage_sans_sonde",
            f"aucune T° valide depuis {age / 60:.0f} min → chauffage coupé",
            [Order(Actuator.CHAUFFAGE, "off", texte="T° non mesurée")],
            AlertSpec(
                "critique",
                f"{ctx.zone} : {msg}",
                f"{ctx.zone}/securite.chauffage_sans_sonde",
                f"{ctx.zone} : T° de nouveau mesurée, chauffage permis",
            ),
        )
    ]


def _warms_up(ctx: Ctx, window: timedelta) -> bool | None:
    """The T° rose by `chauffage_effet_min` over the last `window` (means of its first and
    last fifths, against the noise); None without measures at both ends."""
    edge, first, last = window / 5, [], []
    for ts, v in reversed(ctx.zs.history.get(SensorType.TEMPERATURE, ())):
        age = ctx.now - ts
        if age > window:
            break
        if age <= edge:
            last.append(v)
        elif age >= window - edge:
            first.append(v)
    if not first or not last:
        return None
    rise = sum(last) / len(last) - sum(first) / len(first)
    return rise >= ctx.gh.cfg.securite.chauffage_effet_min


def _heating_without_effect(ctx: Ctx) -> list[Proposal]:
    """Heating on for `chauffage_effet_s`, zone still under its min and not warming up
    (docs/18 S4): stuck relay, dead element, open door, or not enough power. Alert only (the
    heating stays requested), `warning`: a heating at its limit on a cold night is no
    emergency, `securite.t_min` is. Not judged while the fan runs or ran in the window: the
    outside air it brings (critical humidity, mildew) explains a cold zone by itself. Held
    until the T° is back at the min of the recipe, also while the T° is muted."""
    zs, lim, zone = ctx.zs, ctx.gh.cfg.securite, ctx.zone
    if ctx.sp is None or ctx.act(Actuator.CHAUFFAGE) is None:
        zs.heating_no_effect = False
        return []
    lo, t = ctx.sp.temperature(ctx.jour)[0], ctx.value(SensorType.TEMPERATURE)
    window = timedelta(seconds=lim.chauffage_effet_s)
    if t is not None and t >= lo:
        zs.heating_no_effect = False
    elif t is not None and t < lo - ctx.gh.cfg.hysteresis.temperature:
        since = zs.running_since(Actuator.CHAUFFAGE)
        if (
            since is not None
            and ctx.now - since >= window
            and not zs.ran_within(Actuator.VENTILO, ctx.now, window)
            and _warms_up(ctx, window) is False
        ):
            zs.heating_no_effect = True
    if not zs.heating_no_effect:
        return []
    mins = window.total_seconds() / 60
    msg = f"chauffage sans effet : en marche depuis plus de {mins:.0f} min, "
    msg += f"T° {fmt(t)} °C" if t is not None else "T° non mesurée"
    msg += f" sous le min de {fmt(lo)} °C (panne, porte ouverte ou puissance insuffisante)"
    r = ctx.reading(SensorType.TEMPERATURE)
    return [
        _safety(
            ctx,
            "securite.chauffage_sans_effet",
            msg,
            (),
            AlertSpec(
                "warning",
                f"{zone} : {msg}",
                f"{zone}/securite.chauffage_sans_effet",
                f"{zone} : T° revenue à son min, chauffage efficace",
            ),
            [evidence(zone, SensorType.TEMPERATURE, r, seuil=lo)] if r is not None else [],
        )
    ]


def _missing_irrigation(ctx: Ctx) -> list[Proposal]:
    """Watering due and never seen on `etat/pompe_nutri` (docs/22 L15: an almost absent
    irrigation, unnoticed for days, ruined a team of the 2018 challenge, `2019-hemming`).
    Due: an NFT zone (cycles), a soil under its min, or a soil probe without a fresh
    reading (the rule `sol.arrosage` cannot see the soil dry). Alert only: whatever the
    reason (pump refused, node offline, empty tank, wiring), no order would fix it. The
    message says "constatée": a node cut from the broker may be watering on its own."""
    zs, lim, cfg = ctx.zs, ctx.gh.cfg.securite, ctx.act(Actuator.POMPE_NUTRI)
    if cfg is None or ctx.sp is None:
        zs.irrigation_due.clear()
        return []
    missed = max(lim.irrigation_manquee * cfg.delai_min_s, IRRIGATION_MIN_S)
    due: dict[str, tuple[float, str]] = {}  # cause -> (delay before the alert, text)
    dry, capteurs = [], []
    if ctx.zcfg.hydro:
        if ctx.zcfg.cycles:
            due["cycle"] = (missed, "cycles de circulation attendus")
    else:
        muted = []
        declared = {
            c.emplacement
            for c in ctx.gh.cfg.capteurs
            if c.zone == ctx.zone and SensorType.HUMIDITE_SOL in c.mesures and c.emplacement
        }
        for emp in sorted(declared | set(zs.emplacements(SensorType.HUMIDITE_SOL))):
            sp = ctx.gh.emplacement_setpoints(ctx.zone, emp)
            if sp is None or sp.humidite_sol is None:
                continue
            water = soil_water(ctx, emp)
            if water is None:
                muted.append(emp)
            elif water.sec:
                dry.append(emp)
                capteurs += water.preuves
        if dry:
            due["sec"] = (missed, f"sol sec en {', '.join(dry)}")
        if muted:
            text = f"sonde de sol muette en {', '.join(muted)}"
            due["muet"] = (lim.irrigation_sonde_h * 3600, text)
    late = []
    for cause in list(zs.irrigation_due):
        since = zs.irrigation_due[cause]
        if cause not in due or zs.ran_within(Actuator.POMPE_NUTRI, ctx.now, ctx.now - since):
            del zs.irrigation_due[cause]
    for cause, (delay, text) in due.items():
        age = (ctx.now - zs.irrigation_due.setdefault(cause, ctx.now)).total_seconds()
        if age >= delay:
            late.append((age, text))
    if not late:
        return []
    age, causes = max(a for a, _ in late), ", ".join(t for _, t in late)
    msg = (
        f"aucune irrigation constatée depuis {fmt(age / 3600)} h ({causes}) : "
        "vérifier la pompe, la cuve et le nœud"
    )
    alerte = AlertSpec(
        "critique" if ctx.zcfg.hydro else "warning",  # bare roots dry within hours
        f"{ctx.zone} : {msg}",
        f"{ctx.zone}/securite.irrigation_absente",
        f"{ctx.zone} : irrigation de nouveau normale",
    )
    return [_safety(ctx, "securite.irrigation_absente", msg, (), alerte, capteurs)]


def _temperature_limit(ctx: Ctx) -> str | None:
    """ "max" above T max, "min" below T min, held until the T° is back `hysteresis.temperature`
    inside the limit (`ZoneState.t_limite`); None otherwise or without a usable T°."""
    lim, zs = ctx.gh.cfg.securite, ctx.zs
    h = ctx.gh.cfg.hysteresis.temperature
    t = ctx.value(SensorType.TEMPERATURE)
    if t is None:
        zs.t_limite = None
    elif t > lim.t_max or (zs.t_limite == "max" and t > lim.t_max - h):
        zs.t_limite = "max"
    elif t < lim.t_min or (zs.t_limite == "min" and t < lim.t_min + h):
        zs.t_limite = "min"
    else:
        zs.t_limite = None
    return zs.t_limite


def watch_zone(ctx: Ctx) -> list[Proposal]:
    lim = ctx.gh.cfg.securite
    h = ctx.gh.cfg.hysteresis.temperature
    zone, out = ctx.zone, _heating_without_probe(ctx) + _heating_without_effect(ctx)
    out += _missing_irrigation(ctx)
    t = ctx.value(SensorType.TEMPERATURE)
    limite = _temperature_limit(ctx)
    if limite == "max":
        ev = evidence(
            zone, SensorType.TEMPERATURE, ctx.reading(SensorType.TEMPERATURE), seuil=lim.t_max
        )
        msg = f"T° {fmt(t)} °C > max {lim.t_max:g} °C → chauffage coupé"
        if t <= lim.t_max:
            msg = f"T° {fmt(t)} °C, pas encore sous {fmt(lim.t_max - h)} °C → chauffage coupé"
        out.append(
            _safety(
                ctx,
                "securite.t_max",
                msg,
                [Order(Actuator.CHAUFFAGE, "off", texte="T° max")],
                AlertSpec(
                    "critique",
                    f"{zone} : {msg}",
                    f"{zone}/securite.t_max",
                    f"{zone} : T° revenue sous {fmt(lim.t_max - h)} °C",
                ),
                [ev],
                version=2,
            )
        )
    if limite == "min":
        ev = evidence(
            zone, SensorType.TEMPERATURE, ctx.reading(SensorType.TEMPERATURE), seuil=lim.t_min
        )
        msg = f"T° {fmt(t)} °C < min {lim.t_min:g} °C → ventilation coupée"
        if t >= lim.t_min:
            msg = f"T° {fmt(t)} °C, pas encore au-dessus de {fmt(lim.t_min + h)} °C → " + (
                "ventilation coupée"
            )
        out.append(
            _safety(
                ctx,
                "securite.t_min",
                msg,
                [Order(Actuator.VENTILO, "off", texte="T° min")],
                AlertSpec(
                    "critique",
                    f"{zone} : {msg}",
                    f"{zone}/securite.t_min",
                    f"{zone} : T° revenue au-dessus de {fmt(lim.t_min + h)} °C",
                ),
                [ev],
                version=2,
            )
        )

    ph = ctx.value(SensorType.PH)
    if ph is not None and not lim.ph_min <= ph <= lim.ph_max:
        ev = evidence(zone, SensorType.PH, ctx.reading(SensorType.PH))
        msg = f"pH {fmt(ph, 2)} hors de [{lim.ph_min:g} ; {lim.ph_max:g}]"
        orders = (
            [Order(Actuator.POMPE_PH_DOWN, "off", texte="pH hors limites")]
            if ph < lim.ph_min
            else []
        )
        out.append(
            _safety(
                ctx,
                "securite.ph",
                msg,
                orders,
                AlertSpec(
                    "critique",
                    f"{zone} : {msg}",
                    f"{zone}/securite.ph",
                    f"{zone} : pH revenu dans les limites",
                ),
                [ev],
            )
        )

    if ctx.zcfg.cuve:
        level = ctx.value(SensorType.NIVEAU_CUVE)
        if level is not None and level < lim.niveau_cuve_min:
            pumps = [a for a in Actuator if a.is_pump and ctx.zs.actuator_on(a)]
            ev = evidence(
                zone,
                SensorType.NIVEAU_CUVE,
                ctx.reading(SensorType.NIVEAU_CUVE),
                seuil=lim.niveau_cuve_min,
            )
            msg = f"cuve vide ({fmt(level, 0)} %) → pompes interdites"
            out.append(
                _safety(
                    ctx,
                    "securite.cuve_vide",
                    msg,
                    [Order(a, "off", texte="cuve vide") for a in pumps],
                    AlertSpec(
                        "critique",
                        f"{zone} : {msg}",
                        f"{zone}/securite.cuve_vide",
                        f"{zone} : cuve de nouveau remplie",
                    ),
                    [ev],
                )
            )

    presence = ctx.value(SensorType.PRESENCE)
    if presence and ctx.zs.actuator_on(Actuator.BRUMISATEUR):
        ev = evidence(zone, SensorType.PRESENCE, ctx.reading(SensorType.PRESENCE))
        out.append(
            _safety(
                ctx,
                "securite.presence",
                "présence détectée → brumisation suspendue",
                [Order(Actuator.BRUMISATEUR, "off", texte="présence")],
                None,
                [ev],
            )
        )

    out += _jumps(ctx)
    window = timedelta(seconds=lim.capteur_fige_s)
    for sensor in FROZEN_CHECK:
        pts = ctx.zs.recent(sensor, ctx.now, window)
        first = ctx.zs.history.get(sensor)
        if (
            len(pts) >= 10
            and len(set(pts)) == 1
            and first
            and ctx.now - first[0][0] >= window
            and ctx.value(sensor) is not None
        ):
            r = ctx.reading(sensor)
            mins = window.total_seconds() / 60
            rng = PHYSICAL_RANGE[SensorType(sensor)]
            if pts[0] in (rng.min, rng.max):  # docs/24 P5, L5-b: at a bound, not frozen
                borne = "min" if pts[0] == rng.min else "max"
                msg = (
                    f"{zone} : capteur {sensor} de {r.noeud} saturé à {pts[0]:g} {rng.unite} "
                    f"(borne {borne} de sa plage) depuis {mins:.0f} min"
                )
                out.append(
                    _safety(
                        ctx,
                        "securite.capteur_sature",
                        msg,
                        (),
                        AlertSpec(
                            "info",
                            msg,
                            f"{zone}/securite.capteur_sature/{sensor}",
                            f"{zone} : capteur {sensor} de nouveau dans sa plage",
                        ),
                    )
                )
                continue
            msg = f"{zone} : capteur {sensor} de {r.noeud} figé à {pts[0]:g} depuis {mins:.0f} min"
            out.append(
                _safety(
                    ctx,
                    "securite.capteur_fige",
                    msg,
                    (),
                    AlertSpec(
                        "warning",
                        msg,
                        f"{zone}/securite.capteur_fige/{sensor}",
                        f"{zone} : capteur {sensor} de nouveau variable",
                    ),
                )
            )

    for (sensor, emp), r in sorted(
        ctx.zs.readings.items(), key=lambda kv: (kv[0][0], kv[0][1] or "")
    ):
        age = (ctx.now - r.ts).total_seconds()
        if age > lim.capteur_muet_s:
            name = f"{sensor}" + (f" ({emp})" if emp else "")
            key = f"{zone}/securite.capteur_muet/{sensor}/{emp or ''}"
            msg = f"{zone} : capteur {name} de {r.noeud} muet depuis {age / 60:.0f} min"
            out.append(
                _safety(
                    ctx,
                    "securite.capteur_muet",
                    msg,
                    (),
                    AlertSpec("warning", msg, key, f"{zone} : capteur {name} de retour"),
                )
            )
    return out + _never_received(ctx)


def _jumps(ctx: Ctx) -> list[Proposal]:
    """Alert on a held jump (`ZoneState.sauts`, docs/24 P5 L5-a), open `saut_alerte_s` after
    the last one: a burst of outliers, its end included, is one alert. The evidence keeps
    the held reading, which the rules never saw unless the next one confirmed it."""
    zs, zone, out = ctx.zs, ctx.zone, []
    hold = timedelta(seconds=ctx.gh.cfg.securite.saut_alerte_s)
    for sensor, j in sorted(zs.sauts.items()):
        r = j.lecture
        if ctx.now - r.ts > hold:
            del zs.sauts[sensor]
            continue
        msg = (
            f"{zone} : capteur {sensor} de {r.noeud} valeur incohérente "
            f"({j.avant:g} → {r.valeur:g} {r.unite}), écartée jusqu'à confirmation"
        )
        out.append(
            _safety(
                ctx,
                "securite.capteur_saut",
                msg,
                (),
                AlertSpec(
                    "warning",
                    msg,
                    f"{zone}/securite.capteur_saut/{sensor}",
                    f"{zone} : capteur {sensor} de nouveau cohérent",
                ),
                [evidence(zone, sensor, r)],
            )
        )
    return out


def _never_received(ctx: Ctx) -> list[Proposal]:
    """Declared sensors (`serre.yaml`) of the zone with no reading at all `capteur_absent_s`
    after the start: the loop above only sees the received ones (docs/18 C6)."""
    lim, zone, out = ctx.gh.cfg.securite, ctx.zone, []
    up_s = (ctx.now - ctx.zs.first_tick).total_seconds()
    if up_s <= lim.capteur_absent_s:
        return out
    for c in ctx.gh.cfg.capteurs:
        if c.zone != zone:
            continue
        for sensor in c.mesures:
            if (sensor, c.emplacement) in ctx.zs.readings:
                continue
            name = f"{sensor}" + (f" ({c.emplacement})" if c.emplacement else "")
            key = f"{zone}/securite.capteur_absent/{sensor}/{c.emplacement or ''}"
            msg = (
                f"{zone} : capteur {name} de {c.noeud} ({c.id}) jamais reçu "
                f"depuis {up_s / 60:.0f} min"
            )
            out.append(
                _safety(
                    ctx,
                    "securite.capteur_absent",
                    msg,
                    (),
                    AlertSpec("warning", msg, key, f"{zone} : capteur {name} reçu"),
                )
            )
    return out


def _served_zones(node: str, state: GreenhouseState, ctxs: dict[str, Ctx]) -> list[str]:
    """Zones of a node, by its measures or by the configuration (an actuator node publishes
    no measure), or else the first one."""
    served = {
        z for z, zs in state.zones.items() if any(r.noeud == node for r in zs.readings.values())
    }
    for ctx in ctxs.values():
        cfg = ctx.gh.cfg
        served |= {e.zone for e in [*cfg.actionneurs, *cfg.capteurs] if e.noeud == node}
    return sorted(served & set(ctxs)) or sorted(ctxs)[:1]


def _node_clocks(state: GreenhouseState, ctxs: dict[str, Ctx]) -> dict[str, float]:
    """Offset (s, node - controller) of each node clock, the largest one seen for it: its
    readings, and the `etat/` of the actuators it drives (see `GreenhouseState`)."""
    out = dict(state.clock_offset)
    for (zone, actuator), offset in state.state_offset.items():
        ctx = ctxs.get(zone)
        cfg = ctx.act(actuator) if ctx is not None else None
        if cfg is not None and abs(offset) > abs(out.get(cfg.noeud, 0.0)):
            out[cfg.noeud] = offset
    return out


def _clock_alerts(state: GreenhouseState, ctxs: dict[str, Ctx]) -> list[Proposal]:
    if not ctxs:
        return []
    max_s = next(iter(ctxs.values())).gh.cfg.securite.horloge_ecart_max_s
    out = []
    for node, offset in sorted(_node_clocks(state, ctxs).items()):
        if abs(offset) <= max_s:
            continue
        sens = "en avance" if offset > 0 else "en retard"
        msg = f"horloge du nœud {node} {sens} de {abs(offset):.0f} s sur le contrôleur"
        for z in _served_zones(node, state, ctxs):
            out.append(
                _safety(
                    ctxs[z],
                    "securite.horloge_noeud",
                    msg,
                    (),
                    AlertSpec(
                        "warning",
                        f"{z} : {msg}",
                        f"{z}/securite.horloge/{node}",
                        f"{z} : horloge du nœud {node} de nouveau à l'heure",
                    ),
                )
            )
    return out


def watch_nodes(state: GreenhouseState, ctxs: dict[str, Ctx]) -> list[Proposal]:
    """Offline nodes and node clocks: the alert goes to the zones the node serves."""
    out = []
    for node, status in sorted(state.nodes.items()):
        if status != "offline":
            continue
        for z in _served_zones(node, state, ctxs):
            msg = f"nœud {node} hors ligne"
            out.append(
                _safety(
                    ctxs[z],
                    "securite.noeud_offline",
                    msg,
                    (),
                    AlertSpec(
                        "warning",
                        f"{z} : {msg}",
                        f"{z}/securite.offline/{node}",
                        f"{z} : nœud {node} de nouveau en ligne",
                    ),
                )
            )
    return out + _clock_alerts(state, ctxs)


def watch(state: GreenhouseState, ctxs: dict[str, Ctx]) -> list[Proposal]:
    out = []
    for ctx in ctxs.values():
        out += watch_zone(ctx)
    return out + watch_nodes(state, ctxs)
