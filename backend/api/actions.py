"""Action tree (docs/10 §6) and manual actions (docs/10 §5, type `manuelle`)."""

import uuid
from datetime import datetime, timedelta
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from common.mqtt import Actuator, Ordre
from common.mqtt.schemas import Decision

from ..db import models as m
from ..traceability import build_tree, publish_decision, stored_row
from .deps import Db, Now, Pub, User
from .reponses import Route
from .reponses import decisions as rep

# A manual order is for now: kept in a queue while the broker or the bridge of the Pi is cut,
# it must not run hours later. The controller answers `expiree` past this delay.
MANUEL_EXPIRE = timedelta(minutes=5)

router = APIRouter(prefix="/actions", tags=["actions"], route_class=Route)


@router.get("/arbre", response_model=rep.NoeudArbre)
def tree(
    s: Db,
    now: Now,
    zone: str | None = None,
    debut: datetime | None = None,
    fin: datetime | None = None,
) -> dict:
    """Greenhouse → zones → routines (aggregated) / exceptional / safety / manual →
    decisions → actions, over [debut, fin) (default: the last 24 h)."""
    fin = fin or now
    return build_tree(s, debut or fin - timedelta(hours=24), fin, zone)


class Manuelle(BaseModel):
    zone: str = Field(pattern=r"^z\d+$")
    actionneur: Actuator
    action: Literal["on", "off", "pwm"]
    valeur: float | None = None
    duree_s: float | None = None
    utilisateur: str = "ui"
    justification: str = Field(min_length=1)


@router.post("/manuelle", response_model=Decision)
def manual(a: Manuelle, s: Db, now: Now, pub: Pub, u: User) -> dict:
    """A manual order: a decision `manuelle`, born `validee`, that the controller runs
    through safety.py like any other (docs/10 §1: no command without a decision)."""
    a.utilisateur = u or a.utilisateur
    if s.get(m.Zone, a.zone) is None:
        raise HTTPException(404, f"zone inconnue {a.zone}")
    try:
        ordre = Ordre(cible=f"actionneur:{a.actionneur}", action=a.action, valeur=a.valeur,
                      duree_s=a.duree_s, texte=a.justification)  # fmt: skip
    except ValueError as e:
        raise HTTPException(422, str(e).splitlines()[-1]) from e
    d = Decision(
        id=f"dec-{now:%Y%m%d-%H%M}-{a.zone}-ui{uuid.uuid4().hex[:6]}",
        ts=now,
        zone=a.zone,
        niveau="manuel",
        origine=f"ui:{a.utilisateur}",
        regle={"id": "manuel.ui", "version": 1},
        type="manuelle",
        explication=f"{a.justification} → {ordre.label()} (demande de {a.utilisateur})",
        actions=[f"proposee:{ordre.label()}"],
        ordres=[ordre],
        statut="validee",
        expire=now + MANUEL_EXPIRE,
    )
    s.merge(m.Decision(**stored_row(d)))
    s.commit()  # before the controller can answer (docs/18 A3)
    publish_decision(pub, d)
    return d.model_dump(mode="json")
