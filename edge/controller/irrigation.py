"""Soil water of an emplacement, shared by the watering rule and the missing irrigation alarm
(docs/22 L10).

Without calibration, the soil is dry when the raw % of the capacitive probe falls under the min
of the recipe: that % depends on the probe and on the substrate. With a calibration curve
(`eau_sol` of serre.yaml, measured by weighing, docs/09 §5), it is dry once a share of the
easily available water (EAW, from the container capacity to −10 kPa) is used, 0.3 by default
(0.2 to 0.4, `2018-savvas#038.0`), and the dose is what is missing up to the capacity, plus the
drained part.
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
    manque_l: float | None = None  # litres to bring, None without calibration or volume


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
    manque = None
    if e.contenant is not None and e.contenant.volume_l is not None:
        manque = cal.manque(v) * e.contenant.volume_l * (1 + cal.drainage)
    return SoilWater(
        emp,
        used > limit,
        f"{emp} {fmt(100 * used, 0)} % de l'eau disponible consommée > {fmt(100 * limit, 0)} %",
        [
            evidence(ctx.zone, SensorType.HUMIDITE_SOL, r),
            evidence(ctx.zone, SensorType.HUMIDITE_SOL, valeur=used, unite="",
                     agregat="eau_consommee", seuil=limit, emplacement=emp),
        ],
        manque,
    )  # fmt: skip


def dose_s(ctx: Ctx, dry: list[SoilWater], defaut: float) -> float:
    """Pump time for the emplacement that lacks the most water, its flow being shared evenly
    between the emplacements of the zone; `defaut` when one dry emplacement or the pump has no
    volume, curve or flow. At most `duree_max_s`: the rest comes at the next watering."""
    cfg = ctx.act(Actuator.POMPE_NUTRI)
    if not cfg.debit_l_h or any(d.manque_l is None for d in dry):
        return defaut
    share = cfg.debit_l_h / 3600 / max(1, len(ctx.zcfg.emplacements))  # L/s each
    duree = max(d.manque_l for d in dry) / share
    return float(round(min(duree, cfg.duree_max_s or duree)))
