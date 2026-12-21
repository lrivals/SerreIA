"""Leaf wetness threshold calibrated on the site (docs/22 L6).

The controller takes the leaves as wet while HR > `risque.hr_humectation` (90 % by default).
That threshold is local: 80 to 95 % depending on the site, to be set from at least five visual
observations (`2015-rowlandson#009.2`). The user records two states per zone, `mouillee` when
the droplets appear and `seche` once at least 80 % of the canopy is dry; each pair is one wet
spell of known duration. For every threshold, the duration estimated from HR around the spell
is compared with the observed one; the lowest mean error wins.

The result goes in `risque.hr_humectation_zones` of the greenhouse parameters, hence in
serre.yaml at the next publication. Route `/api/humectation`, command
`tools/calibrer_humectation.py`.
"""

from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from statistics import mean, median

from sqlalchemy import select
from sqlalchemy.orm import Session

from common.mqtt import SensorType

from .db import models as m
from .db.session import utc
from .series import series

SEUILS = tuple(range(80, 96))  # %, `2015-rowlandson#009.2`
EPISODES_MIN = 5
ERREUR_MAX_H = 1.0  # median error expected on the site (docs/22 L6)
DUREE_MAX = timedelta(hours=48)  # beyond, a `seche` was forgotten: no pair
MARGE = timedelta(hours=6)  # HR looked at before and after the observed spell
TROU_MAX = timedelta(minutes=15)  # two wet periods closer than this are one; also the time a
# reading stays valid without the next one
COUVERTURE_MIN = 0.9  # share of the observed spell with HR data

Point = tuple[datetime, float]


@dataclass
class Episode:
    debut: datetime
    fin: datetime

    @property
    def heures(self) -> float:
        return (self.fin - self.debut).total_seconds() / 3600


def episodes(observations: Iterable[tuple[datetime, str]]) -> list[Episode]:
    """Wet spells of one zone from its (time, state) observations: the first `mouillee` up to
    the next `seche`. A state repeated adds nothing; a spell over 48 h is dropped."""
    out, debut = [], None
    for ts, etat in sorted(observations):
        if etat == "mouillee":
            if debut is None or ts - debut > DUREE_MAX:
                debut = ts
        elif debut is not None:
            if timedelta(0) < ts - debut <= DUREE_MAX:
                out.append(Episode(debut, ts))
            debut = None
    return out


def _held(points: Sequence[Point], fin: datetime) -> list[tuple[datetime, datetime, float]]:
    """Each reading with the time it stays valid: until the next one, TROU_MAX at most."""
    ends = [t for t, _ in points[1:]] + [fin]
    return [(t, min(e, t + TROU_MAX), v) for (t, v), e in zip(points, ends, strict=True)]


def coverage(points: Sequence[Point], ep: Episode) -> float:
    s = sum(
        max(timedelta(0), min(b, ep.fin) - max(a, ep.debut)).total_seconds()
        for a, b, _ in _held(points, ep.fin)
    )
    return s / (ep.fin - ep.debut).total_seconds()


def estimated_hours(points: Sequence[Point], seuil: float, ep: Episode) -> float:
    """Hours with HR > seuil in the wet periods that touch the observed spell."""
    runs: list[list] = []  # [start, end, wet seconds]
    for a, b, v in _held(points, ep.fin + MARGE):
        if v <= seuil or b <= a:
            continue
        s = (b - a).total_seconds()
        if runs and a - runs[-1][1] <= TROU_MAX:
            runs[-1][1] = b
            runs[-1][2] += s
        else:
            runs.append([a, b, s])
    return sum(s for a, b, s in runs if a < ep.fin and b > ep.debut) / 3600


def calibrate(spells: Sequence[tuple[Episode, Sequence[Point]]], actuel: float) -> dict:
    """Errors per threshold over the spells with enough HR data, and the threshold to use.

    actuel: threshold in service; it settles a tie (the closest wins). `recommande` is None
    under EPISODES_MIN usable spells. `fiable`: median error under 1 h, and not at an end of
    the range, where the best threshold may lie outside it.
    """
    usable = [(e, p) for e, p in spells if p and coverage(p, e) >= COUVERTURE_MIN]
    seuils = []
    for seuil in SEUILS if usable else ():
        err = [abs(estimated_hours(p, seuil, e) - e.heures) for e, p in usable]
        seuils.append({"seuil": seuil, "erreur_moyenne_h": round(mean(err), 3),
                       "erreur_mediane_h": round(median(err), 3)})  # fmt: skip
    out = {
        "actuel": actuel,
        "episodes": len(spells),
        "episodes_utilisables": len(usable),
        "episodes_min": EPISODES_MIN,
        "seuils": seuils,
        "recommande": None,
        "erreur_mediane_h": None,
        "fiable": False,
    }
    if len(usable) >= EPISODES_MIN:
        best = min(seuils, key=lambda r: (r["erreur_moyenne_h"], abs(r["seuil"] - actuel)))
        out["recommande"] = best["seuil"]
        out["erreur_mediane_h"] = best["erreur_mediane_h"]
        out["fiable"] = (
            best["erreur_mediane_h"] < ERREUR_MAX_H and SEUILS[0] < best["seuil"] < SEUILS[-1]
        )
    return out


# --- database ---------------------------------------------------------------------------


def humidity(s: Session, zone: str, ep: Episode) -> list[Point]:
    """HR of the zone per minute around a spell, from the raw measurements (kept one year)."""
    debut, fin = ep.debut - MARGE, ep.fin + MARGE
    found = series(s, zone, [SensorType.HUMIDITE], debut, fin, timedelta(minutes=1),
                   int((fin - debut) / timedelta(minutes=1)) + 1, par_emplacement=False,
                   source="mesure")  # fmt: skip
    return found[0].points if found else []


def current_threshold(serre: m.Serre, zone: str) -> float:
    from edge.controller.config import RisqueCfg

    return RisqueCfg(**(serre.parametres or {}).get("risque", {})).seuil_humectation(zone)


def calibrate_zone(s: Session, serre: m.Serre, zone: str) -> dict:
    q = select(m.Humectation).where(m.Humectation.zone == zone)
    eps = episodes((utc(o.ts), o.etat) for o in s.scalars(q))
    spells = [(e, humidity(s, zone, e)) for e in eps]
    return {
        "zone": zone,
        **calibrate(spells, current_threshold(serre, zone)),
        "liste": [asdict(e) | {"heures": round(e.heures, 2)} for e in eps],
    }


def apply_threshold(serre: m.Serre, zone: str, seuil: float) -> None:
    """Writes the threshold of the zone in the greenhouse parameters (new dicts: the JSON
    column is only saved when it is reassigned)."""
    params = dict(serre.parametres or {})
    risque = dict(params.get("risque") or {})
    risque["hr_humectation_zones"] = {
        **(risque.get("hr_humectation_zones") or {}),
        zone: float(seuil),
    }
    serre.parametres = {**params, "risque": risque}
