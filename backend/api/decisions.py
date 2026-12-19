"""Decision log (docs/10 §2, docs/12 §5): list, record with its evidence and actions,
validation or rejection of a `proposee` decision."""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..agent.consignes import apply_validated
from ..db import models as m
from ..db.session import utc
from ..traceability import (
    answer_decision,
    decision_message,
    decision_record,
    decision_summary,
    publish_decision,
    reconcile,
)
from .deps import Db, Now, Pub, User
from .reponses import Route
from .reponses import decisions as rep

router = APIRouter(prefix="/decisions", tags=["decisions"], route_class=Route)


class Reponse(BaseModel):
    utilisateur: str = "ui"
    commentaire: str | None = None


@router.get("", response_model=list[rep.DecisionResume])
def list_decisions(
    s: Db,
    zone: str | None = None,
    debut: datetime | None = None,
    fin: datetime | None = None,
    type: str | None = None,
    statut: str | None = None,
    limit: Annotated[int, Query(ge=1, le=2000)] = 200,
) -> list[dict]:
    q = select(m.Decision)
    if zone:
        q = q.where(m.Decision.zone == zone)
    if debut:
        q = q.where(m.Decision.ts >= utc(debut))
    if fin:
        q = q.where(m.Decision.ts < utc(fin))
    if type:
        q = q.where(m.Decision.type == type)
    if statut:
        q = q.where(m.Decision.statut == statut)
    return [decision_summary(d) for d in s.scalars(q.order_by(m.Decision.ts.desc()).limit(limit))]


@router.get("/{decision_id}", response_model=rep.DecisionFiche)
def get_decision(decision_id: str, s: Db) -> dict:
    """Record of a decision (docs/12, "fiche décision"): evidence, orders, actions and the
    commands that point to it."""
    d = s.get(m.Decision, decision_id)
    if d is None:
        raise HTTPException(404, f"décision inconnue {decision_id}")
    return decision_record(s, d)


def _answer(s: Session, decision_id: str, statut: str, note: str, now: datetime) -> m.Decision:
    d = answer_decision(s, decision_id, statut, note, now)
    if d is not None:
        return d
    d = s.get(m.Decision, decision_id, populate_existing=True)
    if d is None:
        raise HTTPException(404, f"décision inconnue {decision_id}")
    if d.statut != "proposee":
        raise HTTPException(409, f"{decision_id} est « {d.statut} », pas « proposee »")
    # `reconcile` will mark it
    raise HTTPException(409, f"{decision_id} a expiré le {utc(d.expire).isoformat()}")


def _commit_then_publish(s: Session, pub, d: m.Decision) -> dict:
    """The controller may answer at once: the new status is committed before it is told."""
    message, summary = decision_message(d), decision_summary(d)
    s.commit()
    publish_decision(pub, message)
    return summary


def _note(r: Reponse, verbe: str) -> str:
    note = f" [{verbe} par ui:{r.utilisateur}"
    return note + (f" : {r.commentaire}]" if r.commentaire else "]")


@router.post("/{decision_id}/valider", response_model=rep.DecisionResume)
def validate(decision_id: str, r: Reponse, s: Db, now: Now, pub: Pub, u: User) -> dict:
    """The controller runs the orders of the decision through safety.py, then publishes it
    again (`executee` or `bloquee_securite`) with its commands. A setpoint change of the
    agent is applied here, to the recipe (new `config_version`)."""
    r.utilisateur = u or r.utilisateur  # the user of the session, when logged in
    d = _answer(s, decision_id, "validee", _note(r, "validée"), now)
    apply_validated(s, d, now)  # recipe change proposed by the agent (docs/11 §3)
    return _commit_then_publish(s, pub, d)


@router.post("/{decision_id}/rejeter", response_model=rep.DecisionResume)
def reject(decision_id: str, r: Reponse, s: Db, now: Now, pub: Pub, u: User) -> dict:
    r.utilisateur = u or r.utilisateur
    d = _answer(s, decision_id, "rejetee", _note(r, "rejetée"), now)
    reconcile(s, now)
    return _commit_then_publish(s, pub, d)
