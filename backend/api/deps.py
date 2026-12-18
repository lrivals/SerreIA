"""Dependencies of the routes: database session (one transaction per request), MQTT
publisher, clock and user, all set by `create_app`."""

from datetime import datetime
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session


def session(request: Request):
    with request.app.state.sessions.begin() as s:
        yield s


def publisher(request: Request):
    if request.app.state.publisher is None:
        raise HTTPException(503, "API en lecture seule : pas de connexion MQTT")
    return request.app.state.publisher


def now(request: Request) -> datetime:
    return request.app.state.clock()


# An <img> sends no header: the images take the session token in `?jeton=` (as the WS).
QUERY_TOKEN = ("/api/images/",)


def bearer(request: Request) -> str | None:
    """The token of `Authorization: Bearer <token>`, None without it."""
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    return token if scheme.lower() == "bearer" and token else None


def user(request: Request) -> str | None:
    """The user of the session token (None without authentication)."""
    token = bearer(request)
    if token is None and request.method == "GET" and request.url.path.startswith(QUERY_TOKEN):
        token = request.query_params.get("jeton")
    return request.app.state.auth.user(token, request.app.state.clock())


Db = Annotated[Session, Depends(session)]
Pub = Annotated[object, Depends(publisher)]
Now = Annotated[datetime, Depends(now)]
User = Annotated[str | None, Depends(user)]
