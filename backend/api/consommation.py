"""Consumption (docs/09 §5, docs/12 §2.4): energy, water, inputs and light, estimated from
the actuator states (`backend/consumption.py`) until a power meter is declared."""

from datetime import date, datetime
from typing import Literal

from fastapi import APIRouter
from sqlalchemy import select

from ..consumption import summary
from ..db import models as m
from .deps import Db, Now
from .mesures import zone_setpoints_db
from .reponses import Route
from .reponses import consommation as rep
from .reponses.mesures import Horloge

router = APIRouter(tags=["consommation"], route_class=Route)


@router.get("/horloge", response_model=Horloge)
def horloge(now: Now) -> dict[str, datetime]:
    """Time of the greenhouse. Not the one of the browser with a simulated greenhouse
    (scenario, accelerated) or on a frozen history: "the last 24 h" start from here."""
    return dict(maintenant=now)


@router.get("/consommation", response_model=rep.Consommation)
def consommation(
    s: Db,
    now: Now,
    zone: str | None = None,
    periode: Literal["jour", "semaine", "mois", "trimestre"] = "semaine",
    jour: date | None = None,
) -> dict:
    out = summary(s, periode, zone, jour, now)
    zones = [zone] if zone else list(s.scalars(select(m.Zone.id).order_by(m.Zone.id)))
    cibles = {}
    for z in zones:
        sp = zone_setpoints_db(s, z, now)
        cibles[z] = sp.dli_cible if sp is not None else None
    return dict(out, dli_cible=cibles, estime=True)
