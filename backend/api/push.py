"""Web Push subscriptions of the critical alerts (docs/18 U6, `backend/push.py`).

`GET /api/push/cle` gives the public VAPID key (`applicationServerKey` of the browser),
`POST /api/push/abonnements` records the `PushSubscription` of a browser (its JSON as is),
`DELETE /api/push/abonnements?endpoint=` forgets it, `POST /api/push/test` sends a test
notification to one of them. Behind the token of the rest of the API (A2); 503 with
`SERREIA_PUSH=0`. The endpoint must be an `https` URL on a domain name: the server posts
to it, never to an address of the LAN.
"""

import ipaddress
from typing import Annotated
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select

from ..db import models as m
from ..db.session import utc
from ..push import Pousseur, unb64u
from .deps import Db, Now, User
from .reponses import Route
from .reponses import push as rep

router = APIRouter(prefix="/push", tags=["push"], route_class=Route)

ENDPOINT_MAX = 1024


def _pousseur(request: Request) -> Pousseur:
    p = request.app.state.push
    if p is None:
        raise HTTPException(503, "notifications désactivées sur le serveur (SERREIA_PUSH=0)")
    return p


def _b64(text: str, size: int, name: str) -> bytes:
    try:
        raw = unb64u(text)
    except ValueError:
        raise ValueError(f"{name} : base64url illisible") from None
    if len(raw) != size:
        raise ValueError(f"{name} : {size} octets attendus, {len(raw)} reçus")
    return raw


def _ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def endpoint_valide(url: str) -> str:
    u = urlsplit(url)
    if u.scheme != "https" or not u.hostname:
        raise ValueError("endpoint : URL https attendue")
    host = u.hostname
    if _ip(host):
        raise ValueError("endpoint : nom de domaine attendu, pas une adresse IP")
    if "." not in host or host.endswith((".local", ".localhost", ".lan", ".internal")):
        raise ValueError("endpoint : service de notification public attendu")
    return url


class ClesAbonnement(BaseModel):
    p256dh: str = Field(max_length=128)
    auth: str = Field(max_length=64)

    @field_validator("p256dh")
    @classmethod
    def _p256dh(cls, v: str) -> str:
        raw = _b64(v, 65, "p256dh")
        try:
            ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw)
        except ValueError:
            raise ValueError("p256dh : pas un point P-256") from None
        return v

    @field_validator("auth")
    @classmethod
    def _auth(cls, v: str) -> str:
        _b64(v, 16, "auth")
        return v


class AbonnementIn(BaseModel):
    """`PushSubscription.toJSON()` of the browser."""

    model_config = ConfigDict(extra="ignore")

    endpoint: str = Field(max_length=ENDPOINT_MAX)
    expirationTime: float | None = None  # name given by the browser
    keys: ClesAbonnement

    @field_validator("endpoint")
    @classmethod
    def _endpoint(cls, v: str) -> str:
        return endpoint_valide(v)


class EssaiIn(BaseModel):
    endpoint: str = Field(max_length=ENDPOINT_MAX)


@router.get("/cle", response_model=rep.ClePush)
def cle(request: Request) -> dict:
    return dict(cle=_pousseur(request).cle_publique())


@router.post("/abonnements", status_code=201, response_model=rep.AbonnementPush)
def abonner(body: AbonnementIn, request: Request, response: Response, s: Db, now: Now,
            u: User) -> dict:  # fmt: skip
    """Record (201) or refresh (200, same endpoint: its keys replaced) a subscription."""
    _pousseur(request)
    a = s.scalars(select(m.AbonnementPush).where(m.AbonnementPush.endpoint == body.endpoint))
    a = a.first()
    nouveau = a is None
    if nouveau:
        a = m.AbonnementPush(endpoint=body.endpoint, creation=now, echecs=0)
        s.add(a)
    else:
        response.status_code = 200
    a.p256dh, a.auth, a.utilisateur = body.keys.p256dh, body.keys.auth, u
    s.flush()
    return dict(endpoint=a.endpoint, creation=utc(a.creation), nouveau=nouveau)


@router.delete("/abonnements", status_code=204)
def desabonner(s: Db, endpoint: Annotated[str, Query(max_length=ENDPOINT_MAX)]) -> None:
    """Forget a subscription (unknown: nothing to do)."""
    a = s.scalars(select(m.AbonnementPush).where(m.AbonnementPush.endpoint == endpoint))
    if (a := a.first()) is not None:
        s.delete(a)


@router.post("/test", response_model=rep.EssaiPush)
def essai(body: EssaiIn, request: Request, now: Now) -> dict:
    """Send a test notification to the subscription of `endpoint` (this browser). The
    sending notes its result in a transaction of its own: no session held meanwhile."""
    p = _pousseur(request)
    with request.app.state.sessions() as s:
        q = select(m.AbonnementPush).where(m.AbonnementPush.endpoint == body.endpoint)
        a = s.scalars(q).first()
        sub = None if a is None else (a.endpoint, a.p256dh, a.auth)
    if sub is None:
        raise HTTPException(404, "abonnement inconnu : réactiver les notifications")
    message = dict(titre="SerreIA : notification d'essai",
                   corps="Les alertes critiques s'afficheront ainsi.", url="/systeme",
                   tag="essai", ts=now.isoformat())  # fmt: skip
    r = p.envoyer(*sub, message)
    return dict(ok=r.ok, statut=r.statut, erreur=r.erreur, supprime=r.supprime)
