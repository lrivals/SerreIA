"""FastAPI application: `create_app(sessions, publisher)`.

The database sessions and the MQTT publisher are injected, so that the tests run on
SQLite with the in-memory bus, and so is the agent (docs/11; a scripted LLM in the tests).
Every route is under `/api` (docs/12 §3), the bus relay on `WS /ws/live`, and the built
front (`frontend/dist`) is served for every other path (single page application).

Only `POST /api/decisions/{id}/valider` and `POST /api/actions/manuelle` publish towards
the greenhouse (docs/12 §3): they publish a `Decision` with the status `validee` on
`serre/<zone>/decision`, the controller runs it through `safety.py` (docs/10 §4). Nothing
is ever published on `cmd/` from here. `POST /api/config/publier` installs a new serre.yaml.

Health (docs/18 A5, `sante.py`): `GET /api/health` (authenticated like the rest), `GET
/healthz` (no token, no detail) and `GET /metrics` (Prometheus); every response carries an
`X-Request-ID`.

Web Push (docs/18 U6, `push.py`): the browsers subscribe here; the ingestion sends the
critical alerts, the API only the test notification.
"""

import logging
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session, sessionmaker

from common.paths import resolve

from ..config.export import DEFAULT_OUT
from ..live.bridge import LiveHub, sim_arrete
from ..push import Pousseur
from ..settings import PUSH_CLE, PUSH_SUJET
from . import (
    actions,
    alertes,
    auth,
    consommation,
    decisions,
    equipements,
    humectation,
    live,
    mesures,
    pesees,
    plantes,
    push,
    recoltes,
    regles,
    sante,
    serres,
)
from . import agent as agent_routes
from . import config as config_routes

log = logging.getLogger(__name__)


def _frontend() -> Path:
    """Built front: `frontend/dist` of the repository (or of the site, common.paths), else the
    one unpacked next to the venv of a release (edge/install_release.sh, docs/18 O4)."""
    path = resolve("frontend/dist")
    release = Path(sys.prefix) / "frontend" / "dist"
    return release if not path.is_dir() and release.is_dir() else path


FRONTEND = _frontend()


@dataclass
class Settings:
    password: str | None = None  # SERREIA_UI_PASSWORD: authentication of the whole API
    secret: Path = resolve("data/ui_secret.key")  # signing key of the session tokens
    upload_token: str | None = None  # SERREIA_UPLOAD_TOKEN: POST /api/images of the Pi
    images: Path = resolve("data/images")  # captures received from the camera_service
    images_quota: int | None = 5 * 1024**3  # bytes under `images`; None: no limit
    config_out: Path = DEFAULT_OUT  # versions of serre.yaml
    config_install: Path | None = None  # local controller: serre.yaml replaced atomically
    config_rsync: str | None = None  # Pi: rsync destination of serre.yaml
    frontend: Path | None = FRONTEND
    push: bool = True  # SERREIA_PUSH: Web Push notifications of the critical alerts (U6)
    push_sujet: str = PUSH_SUJET  # SERREIA_PUSH_SUJET: contact of the VAPID token
    push_cle: Path | None = None  # VAPID keys; None: `push_vapid.pem` next to `secret`


def create_app(
    sessions: sessionmaker[Session],
    publisher=None,
    clock: Callable[[], datetime] | None = None,
    agent=None,
    settings: Settings | None = None,
    sim=None,
) -> FastAPI:
    """`publisher`: edge.publisher.Publisher; None: read-only API (validation → 503).
    `agent`: backend.agent.loop.Agent; None: the /agent routes answer 503.
    `sim`: the SimRunner of `--mqtt sim`, watched by `GET /api/health` with its ingestion;
    its death is pushed on `WS /ws/live` (`sim_arrete`, docs/18 A7)."""
    settings = settings or Settings()
    app = FastAPI(title="SerreIA", version="0.1.0")
    app.state.sessions = sessions
    app.state.publisher = publisher
    app.state.clock = clock or (lambda: datetime.now(UTC))
    app.state.agent = agent
    app.state.settings = settings
    app.state.auth = auth.Auth(settings.password, settings.secret, settings.upload_token)
    if settings.password and not settings.upload_token:
        log.warning("SERREIA_UPLOAD_TOKEN absent : POST /api/images demande un jeton de session")
    app.state.push = None  # GET /api/push/cle and POST /api/push/test; keys read at first use
    if settings.push:
        cle = settings.push_cle or settings.secret.with_name(PUSH_CLE)
        app.state.push = Pousseur(sessions, cle, settings.push_sujet, clock=app.state.clock)
    app.state.live = None
    app.state.sim = sim
    app.state.ingestor = getattr(sim, "ingestor", None)  # same process: counters read directly
    app.state.sante = sante.SanteStore()
    app.state.http = sante.HttpStats()
    app.add_middleware(sante.RequestMetrics, stats=app.state.http)
    if publisher is not None and hasattr(publisher, "subscribe"):
        app.state.live = LiveHub()
        app.state.live.attach(publisher)
        app.state.sante.attach(publisher)
    if sim is not None and app.state.live is not None:
        sim.on_stop.append(lambda erreur: app.state.live.push(sim_arrete(erreur)))

    api = APIRouter(prefix="/api", dependencies=[Depends(auth.check)])
    for module in (auth, serres, plantes, equipements, config_routes, mesures, consommation,
                   recoltes, humectation, pesees, alertes, push, decisions, actions, agent_routes,
                   sante, regles):  # fmt: skip
        api.include_router(module.router)
    app.include_router(api)
    app.include_router(live.router)
    app.include_router(sante.ops)
    if settings.frontend is not None and (settings.frontend / "index.html").is_file():
        _serve_front(app, settings.frontend.resolve())
    return app


def _serve_front(app: FastAPI, dist: Path) -> None:
    @app.get("/{path:path}", include_in_schema=False)
    def front(path: str) -> FileResponse:
        if path.split("/", 1)[0] in ("api", "ws"):
            raise HTTPException(404, f"route inconnue /{path}")
        file = (dist / path).resolve()
        if path and file.is_file() and file.is_relative_to(dist):
            return FileResponse(file)
        return FileResponse(dist / "index.html")  # client-side routes
