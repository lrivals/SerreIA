"""Leaf wetness observations and the threshold they give (docs/22 L6, `backend/humectation.py`)."""

from datetime import datetime, timedelta
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy import select

from ..db import models as m
from ..humectation import apply_threshold, calibrate_zone
from .crud import get, row
from .deps import Db, Now
from .reponses import Route
from .reponses import humectation as rep

router = APIRouter(prefix="/humectation", tags=["risque"], route_class=Route)

AVANCE_MAX = timedelta(minutes=5)  # clock of a phone slightly ahead of the server


class HumectationIn(BaseModel):
    zone: str = Field(min_length=1, max_length=16)
    etat: Literal["mouillee", "seche"]
    ts: AwareDatetime | None = None  # when it was seen, default: `il_y_a_min` minutes ago
    il_y_a_min: int = Field(default=0, ge=0, le=2880)
    notes: str | None = Field(default=None, max_length=500)


class AppliquerIn(BaseModel):
    zone: str = Field(min_length=1, max_length=16)


def _serre(s, zone: str) -> m.Serre:
    return get(s, m.Serre, get(s, m.Zone, zone, "zone").serre_id, "serre")


@router.get("", response_model=list[rep.Humectation])
def list_observations(s: Db, zone: str | None = None, limit: int = 50) -> list[dict]:
    """Latest first."""
    q = select(m.Humectation)
    if zone:
        q = q.where(m.Humectation.zone == zone)
    q = q.order_by(m.Humectation.ts.desc(), m.Humectation.id.desc())
    return [row(o) for o in s.scalars(q.limit(max(1, min(limit, 500))))]


@router.post("", status_code=201, response_model=rep.Humectation)
def create_observation(body: HumectationIn, s: Db, now: Now) -> dict:
    get(s, m.Zone, body.zone, "zone")
    if body.ts and body.il_y_a_min:
        raise HTTPException(422, "donner ts ou il_y_a_min, pas les deux")
    ts: datetime = body.ts or now - timedelta(minutes=body.il_y_a_min)
    if ts > now + AVANCE_MAX:
        raise HTTPException(422, "observation dans le futur")
    o = m.Humectation(zone=body.zone, etat=body.etat, ts=ts, notes=body.notes or None, saisie=now)
    s.add(o)
    s.flush()
    return row(o)


@router.delete("/{oid}", status_code=204)
def delete_observation(oid: int, s: Db) -> None:
    s.delete(get(s, m.Humectation, oid, "observation"))


@router.get("/calibration", response_model=rep.Calibration)
def calibration(s: Db, zone: str) -> dict:
    return calibrate_zone(s, _serre(s, zone), zone)


@router.post("/appliquer", response_model=rep.Calibration)
def appliquer(body: AppliquerIn, s: Db) -> dict:
    """Puts the recommended threshold in the greenhouse parameters; the controller gets it at
    the next publication of the configuration, like any change of the constructor."""
    serre = _serre(s, body.zone)
    r = calibrate_zone(s, serre, body.zone)
    if r["recommande"] is None:
        raise HTTPException(
            422,
            f"{r['episodes_utilisables']} épisodes utilisables, il en faut {r['episodes_min']}",
        )
    apply_threshold(serre, body.zone, r["recommande"])
    return {**r, "actuel": float(r["recommande"])}
