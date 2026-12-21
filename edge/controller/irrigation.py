"""Soil water of an emplacement, shared by the watering rule and the missing irrigation alarm
(docs/22 L10).

Without calibration, the soil is dry when the raw % of the capacitive probe falls under the min
of the recipe: that % depends on the probe and on the substrate. With a calibration curve
(`eau_sol` of serre.yaml, measured by weighing, docs/09 §5), it is dry once a share of the
easily available water (EAW, from the container capacity to −10 kPa) is used, 0.3 by default
(0.2 to 0.4, `2018-savvas#038.0`), and the dose is what is missing up to the capacity, plus the
drained part (`drainage`, a share of the water brought).

One pump waters every emplacement of a zone at the same time: a small pot gets the dose of the
big one. Its dripper must be chosen in proportion to its needs, and its measured flow declared in
`eau_sol` (`debit_l_h`); the scenario `arrosage_substrat` measures what is drained.
"""

from dataclasses import dataclass

from common.mqtt import Actuator, PreuveCapteur, SensorType

from .context import Ctx
from .decisions import evidence, fmt


@dataclass
class SoilWater:
    emplacement: str
    sec: bool
    texte: str  # why it is dry, for the explanations
    preuves: list[PreuveCapteur]
    apport_l: float | None = None  # litres to bring, None without calibration or volume
    debit_l_h: float | None = None  # of its dripper, if measured


def soil_water(ctx: Ctx, emp: str) -> SoilWater | None:
    """None without a fresh reading or a soil setpoint (roots in water, no plant)."""
    v = ctx.value(SensorType.HUMIDITE_SOL, emp)
    sp = ctx.gh.emplacement_setpoints(ctx.zone, emp)
    if v is None or sp is None or sp.humidite_sol is None:
        return None
    r = ctx.reading(SensorType.HUMIDITE_SOL, emp)
    cal = ctx.gh.cfg.eau_sol.get(emp)
    if cal is None:
        seuil = sp.humidite_sol[0]
        return SoilWater(emp, v < seuil, f"{emp} {fmt(v, 0)} % < {fmt(seuil, 0)} %",
                         [evidence(ctx.zone, SensorType.HUMIDITE_SOL, r, seuil=seuil)])  # fmt: skip
    used, limit = cal.eau_consommee(v), cal.eau_consommee_max
    e = next(e for e in ctx.zcfg.emplacements if e.id == emp)
    apport = None
    if e.contenant is not None and e.contenant.volume_l is not None:
        apport = cal.apport_l(v, e.contenant.volume_l)
    return SoilWater(
        emp,
        used > limit,
        f"{emp} {fmt(100 * used, 0)} % de l'eau disponible consommée > {fmt(100 * limit, 0)} %",
        [
            evidence(ctx.zone, SensorType.HUMIDITE_SOL, r),
            evidence(ctx.zone, SensorType.HUMIDITE_SOL, valeur=used, unite="",
                     agregat="eau_consommee", seuil=limit, emplacement=emp),
        ],
        apport,
        cal.debit_l_h,
    )  # fmt: skip


def dose_s(ctx: Ctx, dry: list[SoilWater], defaut: float) -> float:
    """Pump time for the dry emplacement that needs the longest watering, at the flow of its
    dripper or, if not measured, an even share of the pump; `defaut` when one of them has no
    volume, curve or flow. At most `duree_max_s`: the rest comes at the next watering."""
    cfg = ctx.act(Actuator.POMPE_NUTRI)
    part = (cfg.debit_l_h or 0) / max(1, len(ctx.zcfg.emplacements))  # L/h each
    if any(d.apport_l is None or not (d.debit_l_h or part) for d in dry):
        return defaut
    duree = max(3600 * d.apport_l / (d.debit_l_h or part) for d in dry)
    return float(round(min(duree, cfg.duree_max_s or duree)))
