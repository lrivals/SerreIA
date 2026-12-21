"""Weighed pots and the calibration of their soil probe (docs/22 L10,
`backend/etalonnage_sol.py`)."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..db import models as m
from ..etalonnage_sol import calibrate_emplacement, probe_value, set_eau_sol
from .crud import get
from .deps import Db, Now
from .reponses import Route
from .reponses import pesees as rep

router = APIRouter(prefix="/pesees", tags=["irrigation"], route_class=Route)


class PeseeIn(BaseModel):
    emplacement: str = Field(min_length=1, max_length=32)
    masse_kg: float = Field(gt=0, le=500)
    sec: bool = False  # pot with its dry substrate, before the first watering
    sonde: float | None = Field(default=None, ge=0, le=100)  # default: what the probe reads now


class Reglages(BaseModel):
    """Settings of the curve; absent: the one in force, or the default."""

    teneur_10kpa: float | None = Field(default=None, gt=0, lt=1)
    eau_consommee_max: float | None = Field(default=None, gt=0, le=1)
    drainage: float | None = Field(default=None, ge=0, le=0.5)
    debit_l_h: float | None = Field(default=None, gt=0)


class AppliquerSolIn(Reglages):
    emplacement: str = Field(min_length=1, max_length=32)


def _pot(s, eid: str) -> tuple[m.Serre, m.Emplacement]:
    e = get(s, m.Emplacement, eid, "emplacement")
    return get(s, m.Serre, get(s, m.Zone, e.zone_id, "zone").serre_id, "serre"), e


@router.get("", response_model=rep.EtalonnageSol)
def etalonnage(s: Db, now: Now, emplacement: str, r: Annotated[Reglages, Depends()]) -> dict:
    """The weighings of an emplacement and the curve they give, not applied."""
    return calibrate_emplacement(s, *_pot(s, emplacement), now, **r.model_dump())


@router.post("", status_code=201, response_model=rep.EtalonnageSol)
def create_pesee(body: PeseeIn, s: Db, now: Now) -> dict:
    serre, e = _pot(s, body.emplacement)
    sonde = None
    if not body.sec:
        sonde = body.sonde if body.sonde is not None else probe_value(s, e.id, now)
        if sonde is None:
            raise HTTPException(422, "sonde muette depuis 15 min : donner la valeur lue")
    s.add(m.Pesee(emplacement=e.id, sec=body.sec, masse_kg=body.masse_kg, sonde=sonde, ts=now))
    s.flush()
    return calibrate_emplacement(s, serre, e, now)


@router.delete("/{pid}", status_code=204)
def delete_pesee(pid: int, s: Db) -> None:
    s.delete(get(s, m.Pesee, pid, "pesée"))


@router.post("/appliquer", response_model=rep.EtalonnageSol)
def appliquer(body: AppliquerSolIn, s: Db, now: Now) -> dict:
    """Puts the curve in the greenhouse parameters; the controller gets it at the next
    publication of the configuration, like any change of the constructor."""
    serre, e = _pot(s, body.emplacement)
    r = calibrate_emplacement(s, serre, e, now, **body.model_dump(exclude={"emplacement"}))
    if r["eau_sol"] is None:
        raise HTTPException(422, r["probleme"])
    set_eau_sol(serre, e.id, r["eau_sol"])
    return {**r, "actuel": r["eau_sol"]}


@router.delete("/etalonnage/{emplacement}", status_code=204)
def retirer(emplacement: str, s: Db) -> None:
    """Back to the min of the recipe and to the fixed duration; the weighings are kept."""
    serre, e = _pot(s, emplacement)
    set_eau_sol(serre, e.id, None)
