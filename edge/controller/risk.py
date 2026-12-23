"""Disease risk indices (docs/06 §4, docs/22 L5, L7): mildew and Botrytis.

Parameters per pathogen and crop: `pathogenes.yaml` (`pathogenes.py`), each with its sources.

Mildew (docs/22 L5), per species of the zone:
- leaf wetness duration (LWD) = hours with HR above `risque.hr_humectation` (per zone
  in `hr_humectation_zones`, docs/22 L6), and the mean
  temperature **during** the wetness (TLWD), not over a fixed 12 h;
- infection when LWD ≥ `lwd_min_h`, TLWD inside `t_humectation` and, when the block asks
  for it, LWD × TLWD ≥ `degres_heures_min` (two-stage model, `2022-liu#004.0`);
- then incubation, when the block gives a rate table: progress += rate(T) × dt at each tick,
  symptoms expected at progress 1 (67 h at 20 °C for cucumber downy mildew). Species
  without a sourced block (tomato…) keep the historical 10 h at 10–25 °C and no incubation;
- mildew confirmed by vision (N captures) in humid air also gives the conditions.
The infection states live in `ZoneState.infections`, kept across restarts (`persist.py`).

Rule `maladie.mildiou.ventilation` (docs/10 §5): conditions → preventive ventilation of
15 min, at most once per `periode_s`, never while the heating runs or is due (docs/24 P5,
L5-c: it gives way to a heating that starts during it), and a warning; an incubation still
running once the air is dry → info alert with the expected date of symptoms. The conditions
have a hysteresis and the warning ends `fin_sans_cause_s` after them (docs/18 C5): HR or the
temperature oscillating around a threshold is one episode, not one alert per minute.

Mildew seen by vision (docs/18 C7): `vision.confirmations` of regles.yaml captures of one
camera, each abnormal for the shared per capture rule (`Greenhouse.decision`, the
`decision:` block of edge/config.yaml: score >= seuil, as vision_alerts and the offline
evaluation) with mildew as its dominant class.

Rule `maladie.botrytis.chauffage_ventilation` (docs/22 L7): at night, mean T° over 1 h in
15–22 °C with HR > 90 % and VPD < 0.5 kPa (`2026-fanourakis#027.0`) → warning; in the last
hours before the day (condensation after the night cooling, `#013.2`), heating and
ventilation together, at most once per `periode_s`. Same episodes as the mildew: wider HR
and temperature thresholds while the alert is open, closed `fin_sans_cause_s` after.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from common.decision import DecisionRule
from common.mqtt import Actuator, Preuves, PreuveVision, SensorType, VisionResult

from .config import VisionCfg
from .context import Ctx
from .decisions import AlertSpec, Order, Proposal, evidence, fmt, rule
from .pathogenes import MildewParams
from .psychro import point_de_rosee, vpd
from .state import Infection, ZoneState
from .vision_alerts import capture_score, dominant_class

RULE_ID = "maladie.mildiou.ventilation"
BOTRYTIS_ID = "maladie.botrytis.chauffage_ventilation"
INCUBATION_GARDE = timedelta(hours=24)  # an infection record is kept this long after symptoms


@dataclass
class SpeciesRisk:
    espece: str  # species of the zone (the infection key)
    params: MildewParams
    infected: bool  # infection criterion met now
    etat: str  # sain | infection | incubation | symptomes_attendus
    progression: float = 0.0
    symptomes: datetime | None = None  # expected date of symptoms


@dataclass
class RiskIndex:
    score: float  # 0..1
    humectation_h: float
    t_moyenne: float | None  # 12 h mean (evidence)
    vision: list[VisionResult]  # confirming captures (latest first), empty if none
    conditions: bool  # agronomic conditions met
    episode: bool = False  # … or ended less than `fin_sans_cause_s` ago
    t_humectation: float | None = None  # mean T° during the current wet spell
    especes: list[SpeciesRisk] = field(default_factory=list)

    @property
    def degres_heures(self) -> float | None:
        if self.t_humectation is None:
            return None
        return self.humectation_h * self.t_humectation


def confirmed(
    zs: ZoneState,
    maladie: str,
    n: int | None = None,
    regle: DecisionRule | None = None,
    allowed: Callable[[str], bool] = lambda camera: True,
) -> list[VisionResult]:
    """Last n captures of one camera all abnormal for `regle` with the same disease class
    (defaults: `VisionCfg.confirmations`, `DecisionRule()`). Cameras not `allowed` (they
    only see species outside the taxonomy, docs/09 §2) are ignored."""
    n = VisionCfg().confirmations if n is None else n
    regle = DecisionRule() if regle is None else regle
    by_cam: dict[str, list[VisionResult]] = {}
    for r in zs.vision:
        if not allowed(r.camera):
            continue
        by_cam.setdefault(r.camera, []).append(r)
    for results in by_cam.values():
        last = sorted(results, key=lambda r: r.ts)[-n:]
        if len(last) == n and all(
            capture_score(r, regle) >= regle.seuil
            and (dominant_class(r) or "").endswith(f"/{maladie}")
            for r in last
        ):
            return last[::-1]
    return []


def mildew_climate(ctx: Ctx, key: str, t: float | None) -> tuple[bool, bool]:
    """(humid, temperature ok) for the mildew, with the wider thresholds while the episode
    `key` is open. Humid: for a mildew already seen; leaf wetness is judged apart."""
    cfg, regles = ctx.gh.cfg.risque, ctx.gh.regles
    held = ctx.zs.episode_open(key, ctx.now, regles.fin_sans_cause_s)
    seuil = cfg.hr_vision_fin if held else cfg.hr_vision
    margin = ctx.gh.cfg.hysteresis.temperature if held else 0.0
    hr = ctx.value(SensorType.HUMIDITE)
    t_ok = t is not None and cfg.t_min - margin <= t <= cfg.t_max + margin
    return hr is not None and hr > seuil, t_ok


def zone_species(ctx: Ctx) -> list[str]:
    """Species of the plants of the zone (sorted, unique); "defaut" for an empty zone."""
    return sorted({p.espece for p in ctx.zcfg.plants}) or ["defaut"]


def wetness(ctx: Ctx) -> tuple[float, float | None]:
    """Current wet spell: (hours, mean T° during it)."""
    wet = ctx.zs.spell(ctx.gh.cfg.risque.seuil_humectation(ctx.zone)).hours(ctx.now)
    if wet <= 0:
        return 0.0, None
    return wet, ctx.zs.mean(SensorType.TEMPERATURE, ctx.now, timedelta(hours=wet))


def _expected(ctx: Ctx, params: MildewParams, rec: Infection) -> datetime | None:
    """Expected date of symptoms at the current temperature."""
    if params.incubation is None:
        return None
    t = ctx.value(SensorType.TEMPERATURE)
    rate = params.incubation.rate(t if t is not None else 20.0)
    if rate <= 0:
        return None
    left = max(0.0, 1 - rec.progression)
    return (rec.maj or ctx.now) + timedelta(hours=left / rate)


def _species(ctx: Ctx, wet: float, t_wet: float | None, margin: float) -> list[SpeciesRisk]:
    """State of each species of the zone; `margin` widens the T° range (open episode)."""
    out = []
    for espece in zone_species(ctx):
        params = ctx.gh.pathogenes.mildew(espece, ctx.gh.cfg.risque)
        infected = params.infected(wet, t_wet, margin)
        sr = SpeciesRisk(espece, params, infected, "infection" if infected else "sain")
        rec = ctx.zs.infections.get(f"mildiou/{espece}")
        if rec is not None:
            sr.progression = rec.progression
            if params.incubation is not None:
                sr.etat = "symptomes_attendus" if rec.progression >= 1 else "incubation"
            else:
                sr.etat = "infection"
            sr.symptomes = _expected(ctx, params, rec)
        out.append(sr)
    return out


def _margin(ctx: Ctx) -> float:
    """T° hysteresis while the mildew episode of the zone is open."""
    held = ctx.zs.episode_open(RULE_ID, ctx.now, ctx.gh.regles.fin_sans_cause_s)
    return ctx.gh.cfg.hysteresis.temperature if held else 0.0


def mildew_risk(ctx: Ctx) -> RiskIndex:
    regles = ctx.gh.regles
    wet, t_wet = wetness(ctx)
    t12 = ctx.zs.mean(SensorType.TEMPERATURE, ctx.now, timedelta(hours=12))
    vision = confirmed(
        ctx.zs,
        "mildiou",
        regles.vision.confirmations,
        ctx.gh.decision,
        allowed=ctx.gh.vision_auto,
    )
    margin = _margin(ctx)
    especes = _species(ctx, wet, t_wet, margin)
    humid, t_ok = mildew_climate(ctx, RULE_ID, t12)
    conditions = any(s.infected for s in especes) or (bool(vision) and humid and t_ok)
    phase = ctx.zs.follow(RULE_ID, ctx.now, conditions, regles.fin_sans_cause_s)
    lwd_min = min(s.params.lwd_min_h for s in especes)
    t_fit = any(s.params.t_ok(t_wet, margin) for s in especes)
    score = min(1.0, wet / lwd_min) * (1.0 if t_fit or (wet == 0 and t_ok) else 0.3)
    if vision:
        score = min(1.0, score + 0.5)
    return RiskIndex(
        score=round(score, 3),
        humectation_h=wet,
        t_moyenne=t12,
        vision=vision,
        conditions=conditions,
        episode=phase in ("cause", "maintien"),
        t_humectation=t_wet,
        especes=especes,
    )


def update_infections(ctx: Ctx, risk: RiskIndex) -> None:
    """Advance the infection state machine of each species of the zone by one tick."""
    t = ctx.value(SensorType.TEMPERATURE)
    for sr in risk.especes:
        key = f"mildiou/{sr.espece}"
        rec = ctx.zs.infections.get(key)
        inc = sr.params.incubation
        if rec is None:
            if sr.infected:
                ctx.zs.infections[key] = Infection(debut=ctx.now, maj=ctx.now)
            continue
        if inc is None:  # no sourced incubation: the state follows the conditions
            if not sr.infected:
                del ctx.zs.infections[key]
            continue
        if t is not None and rec.maj is not None:
            dt_h = max(0.0, (ctx.now - rec.maj).total_seconds() / 3600)
            was = rec.progression
            rec.progression += inc.rate(t) * dt_h
            if was < 1 <= rec.progression:
                rec.atteinte = ctx.now  # reached: start of the keeping delay
        rec.maj = ctx.now
        if rec.progression >= 1 and rec.atteinte is not None:
            if ctx.now - rec.atteinte > INCUBATION_GARDE and not sr.infected:
                del ctx.zs.infections[key]


def _vision_evidence(r: VisionResult, confirmations: int) -> PreuveVision:
    d = max((d for d in r.detections if d.sante == "anormal"), key=lambda d: d.sante_conf)
    return PreuveVision(
        camera=r.camera,
        image_id=r.image_id,
        modele=r.modele,
        classe=d.classe,
        classe_conf=d.classe_conf,
        sante=d.sante,
        sante_conf=d.sante_conf,
        espece=d.espece,
        espece_conf=d.espece_conf,
        bbox=d.bbox,
        score_anomalie=r.score_anomalie,
        confirmations=confirmations,
    )


def _full(ctx: Ctx, actuator: Actuator, duree: float, texte: str) -> Order:
    if ctx.act(actuator).commande == "pwm":
        return Order(actuator, "pwm", 100.0, duree, texte)
    return Order(actuator, "on", None, duree, texte)


def _heating(ctx: Ctx, due: bool = True) -> bool:
    """The heating of the zone runs, is commanded, or (`due`) is about to start (T° under
    the min of the recipe). The preventive mildew ventilation is never run with it, not even
    on a fan already on for another rule (docs/24 P5, L5-c, decided 23/12/2026): Botrytis
    is the only rule that heats and vents together on purpose. It does not start while the
    heating is due, and gives way once the heating runs."""
    zs = ctx.zs
    if ctx.act(Actuator.CHAUFFAGE) is None:
        return False
    p = zs.pending.get(Actuator.CHAUFFAGE)
    if zs.actuator_on(Actuator.CHAUFFAGE) or (p is not None and p.action != "off"):
        return True
    if not due:
        return False
    t = ctx.value(SensorType.TEMPERATURE)
    return ctx.sp is not None and t is not None and t < ctx.sp.temperature(ctx.jour)[0]


def _give_way(ctx: Ctx, fired: datetime | None, duree_s: float) -> list[Order]:
    """The heating runs or is due: the mildew ventilation gives way (L5-c). Its hold on a fan
    started by another rule is dropped, so that rule may stop it; a fan it started itself
    (its last start is this rule's, less than `duree_s` ago, no owner) is stopped."""
    zs = ctx.zs
    co = zs.co_owner.get(Actuator.VENTILO)
    if co is not None and co[0] == RULE_ID:
        del zs.co_owner[Actuator.VENTILO]
    started = zs.last_on.get(Actuator.VENTILO)
    if (
        fired is not None
        and started == fired
        and (ctx.now - fired).total_seconds() < duree_s
        and zs.actuator_on(Actuator.VENTILO)
        and zs.owner.get(Actuator.VENTILO) is None
    ):
        return [Order(Actuator.VENTILO, "off", texte="chauffage en marche")]
    return []


def _state_text(risk: RiskIndex, tz) -> str:
    parts = []
    for s in risk.especes:
        if s.etat == "sain":
            continue
        txt = f"{s.espece} : {s.etat}"
        if s.params.espece == "defaut":
            txt += " (seuils non sourcés)"
        if s.params.incubation is not None:
            txt += f" {fmt(min(s.progression, 1) * 100, 0)} %"
            if s.symptomes is not None and s.progression < 1:
                txt += f", symptômes attendus vers {s.symptomes.astimezone(tz):%d/%m %H:%M}"
        parts.append(txt)
    return " ; ".join(parts)


def mildew(ctx: Ctx) -> list[Proposal]:
    cfg = ctx.gh.cfg.risque
    margin = _margin(ctx)  # before `mildew_risk`, which may open the episode
    risk = mildew_risk(ctx)
    update_infections(ctx, risk)
    risk.especes = _species(ctx, risk.humectation_h, risk.t_humectation, margin)  # updated
    zone = ctx.zone
    if not risk.episode or risk.t_moyenne is None:
        return _incubation_watch(ctx, risk)
    capteurs = [
        evidence(
            zone,
            SensorType.HUMIDITE,
            valeur=risk.humectation_h,
            unite="h",
            agregat="duree_au_dessus",
            seuil=cfg.seuil_humectation(zone),
        ),
        evidence(
            zone, SensorType.TEMPERATURE, valeur=risk.t_moyenne, unite="°C", agregat="moyenne_12h"
        ),
        evidence(zone, SensorType.HUMIDITE, valeur=risk.score, unite="", agregat="indice_risque"),
    ]
    if risk.t_humectation is not None:
        capteurs += [
            evidence(zone, SensorType.TEMPERATURE, valeur=risk.t_humectation, unite="°C",
                     agregat="moyenne_humectation"),
            evidence(zone, SensorType.TEMPERATURE, valeur=risk.degres_heures, unite="h·°C",
                     agregat="degres_heures"),
        ]  # fmt: skip
    t_txt = risk.t_humectation if risk.t_humectation is not None else risk.t_moyenne
    seuil = cfg.seuil_humectation(zone)
    why = f"HR > {seuil:g} % depuis {fmt(risk.humectation_h)} h à {fmt(t_txt)} °C"
    if risk.vision:
        why += f", mildiou vu sur {risk.vision[0].camera} ({len(risk.vision)} captures)"
    orders, fired = [], ctx.zs.rule_fired.get(RULE_ID)
    heating = _heating(ctx)
    if _heating(ctx, due=False):
        orders += _give_way(ctx, fired, cfg.ventilation_s)
    if (
        risk.conditions  # not while the episode is only held
        and ctx.act(Actuator.VENTILO)
        and not heating
        and (fired is None or ctx.now - fired >= timedelta(seconds=cfg.periode_s))
    ):
        orders.append(
            _full(ctx, Actuator.VENTILO, cfg.ventilation_s, "ventilation préventive mildiou")
        )
    msg = f"{why} → risque mildiou {fmt(risk.score, 2)}"
    state = _state_text(risk, ctx.local.tzinfo)
    if state:
        msg += f" ({state})"
    if orders and orders[0].is_on:
        msg += f", ventilation {cfg.ventilation_s / 60:g} min"
    elif orders:
        msg += ", chauffage en marche → ventilation mildiou arrêtée"
    elif heating and risk.conditions:
        msg += ", pas de ventilation : chauffage en marche ou demandé"
    return [
        Proposal(
            zone=zone,
            regle=rule(RULE_ID, 3),
            niveau=1,
            type="exceptionnelle",
            explication=msg,
            orders=orders,
            alerte=AlertSpec(
                "warning",
                f"{zone} : risque mildiou ({why})",
                f"{zone}/{RULE_ID}",
                f"{zone} : conditions mildiou terminées",
            ),
            preuves=Preuves(
                capteurs=capteurs + _incubation_evidence(ctx, risk),
                vision=[_vision_evidence(r, len(risk.vision)) for r in risk.vision],
                consignes=ctx.sp.as_evidence() if ctx.sp else {},
            ),
        )
    ]


def _incubation_evidence(ctx: Ctx, risk: RiskIndex):
    return [
        evidence(ctx.zone, SensorType.TEMPERATURE, valeur=min(s.progression, 1.0), unite="",
                 agregat="incubation")
        for s in risk.especes
        if s.params.incubation is not None and s.etat != "sain"
    ]  # fmt: skip


def _incubation_watch(ctx: Ctx, risk: RiskIndex) -> list[Proposal]:
    """Dry air but an incubation running: info alert with the expected symptoms."""
    running = [s for s in risk.especes if s.etat in ("incubation", "symptomes_attendus")]
    if not running:
        return []
    msg = f"mildiou en incubation ({_state_text(risk, ctx.local.tzinfo)}) : inspecter les plantes"
    return [
        Proposal(
            zone=ctx.zone,
            regle=rule(RULE_ID, 3),
            niveau=1,
            type="exceptionnelle",
            explication=msg,
            alerte=AlertSpec(
                "info",
                f"{ctx.zone} : {msg}",
                f"{ctx.zone}/maladie.mildiou.incubation",
                f"{ctx.zone} : incubation mildiou terminée",
            ),
            preuves=Preuves(
                capteurs=_incubation_evidence(ctx, risk),
                consignes=ctx.sp.as_evidence() if ctx.sp else {},
            ),
        )
    ]


# --- Botrytis (docs/22 L7) ----------------------------------------------------------------


@dataclass
class BotrytisIndex:
    conditions: bool
    episode: bool  # conditions, or ended less than `fin_sans_cause_s` ago
    t: float | None
    hr: float | None
    vpd: float | None
    ecart_rosee: float | None
    fin_de_nuit: bool


def botrytis_risk(ctx: Ctx) -> BotrytisIndex:
    cfg = ctx.gh.pathogenes.botrytis
    hour = timedelta(hours=1)
    t = ctx.zs.mean(SensorType.TEMPERATURE, ctx.now, hour)
    hr = ctx.zs.mean(SensorType.HUMIDITE, ctx.now, hour)
    if t is None or hr is None or ctx.sp is None:
        return BotrytisIndex(False, False, t, hr, None, None, False)
    v, gap = vpd(t, hr), t - point_de_rosee(t, hr)
    start, _ = ctx.window()
    nxt = start if start > ctx.local else start + timedelta(days=1)
    end_of_night = not ctx.jour and nxt - ctx.local <= timedelta(hours=cfg.fenetre_fin_nuit_h)
    fin_s, hyst = ctx.gh.regles.fin_sans_cause_s, ctx.gh.cfg.hysteresis
    held = ctx.zs.episode_open(BOTRYTIS_ID, ctx.now, fin_s)
    dt, dh = (hyst.temperature, hyst.humidite) if held else (0.0, 0.0)
    ok = not ctx.jour and cfg.t[0] - dt <= t <= cfg.t[1] + dt
    ok = ok and hr > cfg.hr_min - dh and v < cfg.vpd_max
    phase = ctx.zs.follow(BOTRYTIS_ID, ctx.now, ok, fin_s)
    return BotrytisIndex(ok, phase in ("cause", "maintien"), t, hr, v, gap, end_of_night)


def botrytis(ctx: Ctx) -> list[Proposal]:
    b = botrytis_risk(ctx)
    if not b.episode:
        return []
    cfg, risque = ctx.gh.pathogenes.botrytis, ctx.gh.cfg.risque
    zone = ctx.zone
    why = (
        f"nuit à {fmt(b.t)} °C, HR {fmt(b.hr)} %, VPD {fmt(b.vpd, 2)} kPa "
        f"(rosée à {fmt(b.ecart_rosee)} °C de l'air)"
    )
    orders, fired = [], ctx.zs.rule_fired.get(BOTRYTIS_ID)
    due = fired is None or ctx.now - fired >= timedelta(seconds=risque.periode_s)
    if (
        b.conditions
        and b.fin_de_nuit
        and due
        and ctx.act(Actuator.CHAUFFAGE)
        and ctx.act(Actuator.VENTILO)
    ):
        orders = [
            _full(ctx, Actuator.CHAUFFAGE, cfg.chauffage_s, "Botrytis : chauffer pour sécher"),
            _full(ctx, Actuator.VENTILO, cfg.ventilation_s, "Botrytis : évacuer l'humidité"),
        ]
    msg = f"{why} → risque Botrytis"
    if orders:
        msg += (
            f", fin de nuit : chauffage {cfg.chauffage_s / 60:g} min et ventilation "
            f"{cfg.ventilation_s / 60:g} min"
        )
    capteurs = [
        evidence(zone, SensorType.TEMPERATURE, valeur=b.t, unite="°C", agregat="moyenne_1h"),
        evidence(zone, SensorType.HUMIDITE, valeur=b.hr, unite="%", agregat="moyenne_1h",
                 seuil=cfg.hr_min),
        evidence(zone, SensorType.HUMIDITE, valeur=b.vpd, unite="kPa", agregat="vpd",
                 seuil=cfg.vpd_max),
        evidence(zone, SensorType.TEMPERATURE, valeur=b.ecart_rosee, unite="°C",
                 agregat="ecart_point_de_rosee"),
    ]  # fmt: skip
    return [
        Proposal(
            zone=zone,
            regle=rule(BOTRYTIS_ID),
            niveau=1,
            type="exceptionnelle",
            explication=msg,
            orders=orders,
            alerte=AlertSpec(
                "warning",
                f"{zone} : risque Botrytis ({why})",
                f"{zone}/{BOTRYTIS_ID}",
                f"{zone} : conditions Botrytis terminées",
            ),
            preuves=Preuves(capteurs=capteurs, consignes=ctx.sp.as_evidence()),
        )
    ]
