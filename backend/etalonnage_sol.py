"""Calibration of a soil probe by weighing its pot (docs/22 L10, procedure in docs/09 §5).

The user weighs the pot with dry substrate once (`sec`), then watered and drained, then two or
three times while it dries, over several days. 1 kg of water is 1 L, so the volumetric water
content is (mass − dry mass) / volume of the container. The wettest weighing gives the container
capacity. Weighings that contradict each other (a drier pot read wetter by the probe) are
averaged together, for the curve must increase.

The result goes in `eau_sol` of the greenhouse parameters, hence in serre.yaml at the next
publication. Routes `/api/pesees`.
"""

from datetime import datetime, timedelta
from statistics import mean, median

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from common.mqtt import SensorType
from edge.controller.config import EauSolCfg

from .db import models as m
from .db.session import utc

POINTS_MAX = 8  # of EauSolCfg.points
ECART_FIABLE = 0.03  # largest gap between a weighing and the curve, volumetric content
SONDE_MAX_AGE = timedelta(minutes=15)

Pesee = tuple[float, float]  # probe %, water content


def probe_value(s: Session, emplacement: str, now: datetime) -> float | None:
    """What the probe of the emplacement reads now: median of its last valid readings."""
    q = select(m.Mesure.valeur).where(
        m.Mesure.type == SensorType.HUMIDITE_SOL,
        m.Mesure.emplacement == emplacement,
        m.Mesure.qualite == "ok",
        m.Mesure.ts > now - SONDE_MAX_AGE,
        m.Mesure.ts <= now,
    )
    values = list(s.scalars(q))
    return round(median(values), 1) if values else None


def curve(points: list[Pesee]) -> list[Pesee]:
    """Strictly increasing curve through the weighings: isotonic regression, the weighings in
    disorder being replaced by their mean."""
    blocks: list[list[Pesee]] = []
    for p in sorted(points):
        blocks.append([p])
        while len(blocks) > 1 and (
            blocks[-2][-1][0] == blocks[-1][0][0]  # same probe value
            or mean(y for _, y in blocks[-2]) >= mean(y for _, y in blocks[-1])
        ):
            blocks[-2:] = [blocks[-2] + blocks[-1]]
    out = [(round(mean(x for x, _ in b), 1), round(mean(y for _, y in b), 4)) for b in blocks]
    if len(out) > POINTS_MAX:  # evenly picked, both ends kept
        step = (len(out) - 1) / (POINTS_MAX - 1)
        out = [out[round(i * step)] for i in range(POINTS_MAX)]
    return out


def calibrate(
    seche_kg: float | None, pesees: list[tuple[float, float]], volume_l: float | None, **reglages
) -> dict:
    """`pesees`: (probe %, mass in kg). `reglages`: the other fields of `EauSolCfg`, of which
    `teneur_10kpa` (None: not given yet). `eau_sol` is None as long as `probleme` says why."""
    out = {"teneurs": [], "eau_sol": None, "ecart_max": None, "fiable": False}
    if not volume_l:
        return out | {"probleme": "volume du contenant inconnu"}
    if seche_kg is None:
        return out | {"probleme": "peser d'abord le pot avec son substrat sec"}
    points = [(x, round((kg - seche_kg) / volume_l, 4)) for x, kg in pesees]
    out["teneurs"] = [y for _, y in points]
    if any(not 0 <= y < 1 for y in out["teneurs"]):
        return out | {"probleme": "pesée impossible : plus légère que le pot sec, ou plus d'un "
                                  "litre d'eau par litre de substrat"}  # fmt: skip
    courbe = curve(points)
    if len(courbe) < 2:
        return out | {"probleme": "il faut au moins deux pesées à des humidités différentes"}
    teneur = reglages.get("teneur_10kpa")
    if teneur is None:
        return out | {"probleme": "donner la teneur en eau à −10 kPa (fiche du substrat)"}
    capacite = courbe[-1][1]
    if teneur >= capacite:
        return out | {"probleme": f"teneur à −10 kPa au-dessus de la capacité mesurée "
                                  f"({capacite:.2f})"}  # fmt: skip
    if courbe[0][1] > teneur:
        sec = f"{courbe[0][1]:.2f}, il faut descendre à {teneur:g}"
        return out | {"probleme": f"laisser sécher encore : la pesée la plus sèche est à {sec}"}
    try:
        cfg = EauSolCfg(points=courbe, capacite=capacite, **reglages)
    except ValidationError as e:
        return out | {"probleme": "; ".join(x["msg"] for x in e.errors())}
    ecart = max(abs(cfg.teneur(x) - y) for x, y in points)
    return out | {
        "probleme": None,
        "eau_sol": cfg.model_dump(mode="json"),
        "ecart_max": round(ecart, 4),
        "fiable": len(courbe) >= 3 and ecart <= ECART_FIABLE,
    }


def current(serre: m.Serre, emplacement: str) -> dict | None:
    return ((serre.parametres or {}).get("eau_sol") or {}).get(emplacement)


def calibrate_emplacement(
    s: Session, serre: m.Serre, e: m.Emplacement, now: datetime, **reglages
) -> dict:
    """The weighings of an emplacement and the curve they give. A setting left to None is the
    one in force, or the default of `EauSolCfg`."""
    q = select(m.Pesee).where(m.Pesee.emplacement == e.id).order_by(m.Pesee.ts, m.Pesee.id)
    rows = list(s.scalars(q))
    seche = next((p.masse_kg for p in reversed(rows) if p.sec), None)
    humides = [p for p in rows if not p.sec]
    pot = s.get(m.Contenant, e.contenant_id) if e.contenant_id else None
    volume = pot.volume_l if pot else None
    actuel = current(serre, e.id)
    garde = {k: v for k, v in (actuel or {}).items() if k not in ("points", "capacite")}
    valeurs = garde | {k: v for k, v in reglages.items() if v is not None}
    r = calibrate(seche, [(p.sonde, p.masse_kg) for p in humides], volume, **valeurs)
    teneurs = dict(zip((p.id for p in humides), r.pop("teneurs"), strict=False))
    return {
        "emplacement": e.id,
        "volume_l": volume,
        "sonde": probe_value(s, e.id, now),
        "actuel": actuel,
        "pesees": [
            dict(id=p.id, sec=p.sec, masse_kg=p.masse_kg, sonde=p.sonde, ts=utc(p.ts),
                 teneur=teneurs.get(p.id))
            for p in rows
        ],
        **r,
    }  # fmt: skip


def set_eau_sol(serre: m.Serre, emplacement: str, eau_sol: dict | None) -> None:
    """Writes, or removes, the curve of an emplacement in the greenhouse parameters (new dicts:
    the JSON column is only saved when it is reassigned)."""
    params = dict(serre.parametres or {})
    courbes = {k: v for k, v in (params.get("eau_sol") or {}).items() if k != emplacement}
    if eau_sol is not None:
        courbes[emplacement] = eau_sol
    serre.parametres = {**params, "eau_sol": courbes}


def forget(s: Session, serre: m.Serre, emplacement: str) -> None:
    """A deleted emplacement: another pot could get its id."""
    for p in s.scalars(select(m.Pesee).where(m.Pesee.emplacement == emplacement)):
        s.delete(p)
    if current(serre, emplacement) is not None:
        set_eau_sol(serre, emplacement, None)
