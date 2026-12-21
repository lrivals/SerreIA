"""Harvests (docs/22 L15): typed by the user, base of the indicators per kg of
`GET /api/consommation` (`backend/consumption.py`)."""

from datetime import date
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from ..consumption import day_bounds
from ..db import models as m
from ..db.session import utc
from .crud import get, row
from .deps import Db, Now
from .reponses import Route
from .reponses import consommation as rep

router = APIRouter(prefix="/recoltes", tags=["consommation"], route_class=Route)


class RecolteIn(BaseModel):
    plante_id: str = Field(min_length=1, max_length=64)
    masse_g: float = Field(gt=0, le=100_000)
    jour: date | None = None  # local day, default: today
    notes: str | None = Field(default=None, max_length=500)


def _place(s, plante_id: str, jour: date, fuseau: str) -> m.Emplacement:
    """Where the plant was at the end of `jour`: its last assignment started by then, else
    its first one (plant recorded in the application after that day)."""
    affs = s.scalars(
        select(m.Affectation)
        .where(m.Affectation.plante_id == plante_id)
        .order_by(m.Affectation.debut, m.Affectation.id)
    ).all()
    if not affs:
        raise HTTPException(422, f"plante {plante_id} jamais placée dans la serre")
    _, fin = day_bounds(jour, fuseau)
    past = [a for a in affs if utc(a.debut) < fin]
    return s.get(m.Emplacement, (past[-1] if past else affs[0]).emplacement_id)


@router.get("", response_model=list[rep.Recolte])
def list_recoltes(
    s: Db,
    zone: str | None = None,
    plante: str | None = None,
    du: date | None = None,
    au: date | None = None,
) -> list[dict]:
    """Latest first; `du` and `au` included."""
    q = select(m.Recolte)
    if zone:
        q = q.where(m.Recolte.zone == zone)
    if plante:
        q = q.where(m.Recolte.plante_id == plante)
    if du:
        q = q.where(m.Recolte.jour >= du)
    if au:
        q = q.where(m.Recolte.jour <= au)
    return [row(r) for r in s.scalars(q.order_by(m.Recolte.jour.desc(), m.Recolte.id.desc()))]


@router.post("", status_code=201, response_model=rep.Recolte)
def create_recolte(body: RecolteIn, s: Db, now: Now) -> dict:
    get(s, m.Plante, body.plante_id, "plante")
    fuseau = s.scalars(select(m.Serre.fuseau)).first() or "UTC"
    today = now.astimezone(ZoneInfo(fuseau)).date()
    jour = body.jour or today
    if jour > today:
        raise HTTPException(422, f"récolte dans le futur ({jour}, on est le {today})")
    emp = _place(s, body.plante_id, jour, fuseau)
    r = m.Recolte(jour=jour, plante_id=body.plante_id, zone=emp.zone_id, emplacement_id=emp.id,
                  masse_g=body.masse_g, notes=body.notes or None, ts=now)  # fmt: skip
    s.add(r)
    s.flush()
    return row(r)


@router.delete("/{rid}", status_code=204)
def delete_recolte(rid: int, s: Db) -> None:
    """A typing mistake: deleted, then typed again."""
    s.delete(get(s, m.Recolte, rid, "récolte"))
