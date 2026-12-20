"""Health and metrics of the server (docs/18 A5, screen « Système » U9).

- `GET /api/health`: database reachable, MQTT broker connected, age of the last message of
  every node, the controller (status and counters), the ingestion (queue, `perdus`), the
  simulation thread and the budgets of the agent (tokens, euros, docs/18 G3). 200 when the
  database answers (with `ok` false and the `problemes` when something else is wrong), 503
  when it does not. Behind the authentication of the API, like any other route (docs/18 A2).
- `GET /healthz`: the database only, no detail, no token: systemd, edge/deploy.sh.
- `GET /metrics`: text format of Prometheus, written by hand: the same figures, and the
  count and total duration of the requests per route template. No token from the machine
  itself (127.0.0.1, ::1); from elsewhere, the token of the session when the API has a
  password. Behind a reverse proxy on the same machine, the client IP comes from
  X-Forwarded-For (uvicorn, proxies of `SERREIA_PROXIES`): a remote client is not local.

The controller and the ingestion publish their counters on `serre/<noeud>/sante` (retained,
`common.mqtt.Sante`): `SanteStore` keeps the last one of each. When the ingestion runs in
the process of the API (`--mqtt sim`), its counters are read directly.

`RequestMetrics` (ASGI middleware) times every HTTP request and sends back its
`X-Request-ID` (the one received if it is sane, otherwise a new one), also set in
`common.journaux.REQUEST_ID` while the request is served: the `request_id` of the JSON logs.
"""

import re
import threading
import time
import uuid
from datetime import datetime, timedelta
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel
from sqlalchemy import func, select, text
from starlette.datastructures import MutableHeaders

from common.journaux import REQUEST_ID
from common.mqtt import SANTE_SUBSCRIPTION, Sante, decode, parse_topic

from ..agent.couts import cout_journal
from ..db import models as m
from ..db.session import utc
from .deps import user
from .equipements import list_noeuds

CONTROLEUR = "pi-controller"  # edge/controller/service.py NODE
INGESTION = "backend-ingestion"  # backend/ingestion/__main__.py NODE
SANTE_MAX_S = 60.0  # counters older than this: the service is silent (tick of 10 s)
LOCAL = ("127.0.0.1", "::1", "localhost")
_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

router = APIRouter(tags=["systeme"])
ops = APIRouter(include_in_schema=False)  # /healthz and /metrics, outside /api


# --- counters received on serre/<noeud>/sante ---------------------------------------------


class SanteStore:
    """Last `Sante` of every service, from the retained `serre/+/sante`."""

    def __init__(self):
        self.last: dict[str, Sante] = {}

    def attach(self, bus) -> None:
        bus.subscribe(SANTE_SUBSCRIPTION, self.on_message)

    def on_message(self, topic: str, payload: bytes | str) -> None:
        try:
            node, message = parse_topic(topic).scope, decode(topic, payload)
        except ValueError:
            return
        if isinstance(message, Sante):
            self.last[node] = message


# --- request metrics ----------------------------------------------------------------------


class HttpStats:
    def __init__(self):
        self.lock = threading.Lock()
        self.requetes: dict[tuple[str, str, int], int] = {}  # (method, route, code)
        self.durees: dict[tuple[str, str], list[float]] = {}  # (method, route) -> [n, sum]

    def observe(self, method: str, route: str, code: int, duree_s: float) -> None:
        with self.lock:
            key = (method, route, code)
            self.requetes[key] = self.requetes.get(key, 0) + 1
            d = self.durees.setdefault((method, route), [0, 0.0])
            d[0] += 1
            d[1] += duree_s


class RequestMetrics:
    """Pure ASGI (the SSE of the agent streams through untouched): route template, status,
    duration until the last byte, and the `X-Request-ID` header."""

    def __init__(self, app, stats: HttpStats):
        self.app, self.stats = app, stats

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        rid = dict(scope.get("headers") or ()).get(b"x-request-id", b"").decode("latin-1")
        rid = rid if _REQUEST_ID.match(rid) else uuid.uuid4().hex
        t0, code = time.perf_counter(), 500

        async def send_with_id(message):
            nonlocal code
            if message["type"] == "http.response.start":
                code = message["status"]
                MutableHeaders(scope=message).append("X-Request-ID", rid)
            await send(message)

        token = REQUEST_ID.set(rid)  # in the JSON logs of the request (common/journaux.py)
        try:
            await self.app(scope, receive, send_with_id)
        finally:
            REQUEST_ID.reset(token)
            self.stats.observe(scope["method"], _template(scope), code, time.perf_counter() - t0)


def _template(scope) -> str:
    """Path of the matched route with its parameters (`/api/zones/{zid}/plan`), rebuilt from
    the path and `path_params` (the route of an included router has no prefix); "autre"
    without a route. Bounded label values for /metrics."""
    if scope.get("route") is None:
        return "autre"
    path, out, pos = scope["path"], "", 0
    for name, value in scope.get("path_params", {}).items():
        needle, i = f"/{value}", pos
        while (i := path.find(needle, i)) >= 0:
            end = i + len(needle)
            if end == len(path) or path[end] == "/":
                out += path[pos:i] + "/{" + name + "}"
                pos = end
                break
            i += 1
    return out + path[pos:]


# --- GET /api/health ----------------------------------------------------------------------


class BaseSante(BaseModel):
    ok: bool
    erreur: str | None = None


class BrokerSante(BaseModel):
    # broker: MQTT client; simulation: bus of `--mqtt sim`; interne: in-memory bus (tests);
    # aucun: read-only API
    mode: Literal["broker", "simulation", "interne", "aucun"]
    connecte: bool | None = None


class NoeudSante(BaseModel):
    id: str
    status: Literal["online", "offline"] | None
    en_ligne: bool
    dernier_message: datetime | None  # status, measurement or actuator state
    age_s: float | None
    zones: list[str]


class ControleurSante(BaseModel):
    status: Literal["online", "offline"] | None
    ts: datetime | None = None  # last counters received
    age_s: float | None = None
    depuis: datetime | None = None
    ticks: int | None = None
    erreurs: int | None = None
    duree_tick_s: float | None = None


class IngestionSante(BaseModel):
    source: Literal["processus", "mqtt"]  # same process as the API, or serre/…/sante
    ts: datetime | None = None
    age_s: float | None = None
    recus: int
    rejets: int
    ecrits: int
    perdus: int
    file: int


class SimulationSante(BaseModel):
    en_marche: bool
    t: datetime
    accel: float
    erreur: str | None = None


class AgentSante(BaseModel):
    disponible: bool
    modele: str | None = None
    tokens_24h: int | None = None  # logged in agent_journal (input + output, cache included)
    budget_jour: int | None = None
    # Cost of the logged tokens over 24 h (docs/18 G3, backend/agent/couts.py); models
    # without a price leave their tokens out of it (`tokens_sans_prix`).
    cout_24h_eur: float | None = None
    tokens_sans_prix: int | None = None
    budget_jour_eur: float | None = None  # None: no budget in euros


class Health(BaseModel):
    ok: bool
    problemes: list[str]
    maintenant: datetime
    base: BaseSante
    broker: BrokerSante
    noeuds: list[NoeudSante]
    controleur: ControleurSante | None
    ingestion: IngestionSante | None
    simulation: SimulationSante | None
    agent: AgentSante


def _age(now: datetime, ts: datetime | None) -> float | None:
    return None if ts is None else max(0.0, (now - utc(ts)).total_seconds())


def _broker(app) -> BrokerSante:
    pub = app.state.publisher
    if pub is None:
        return BrokerSante(mode="aucun")
    if app.state.sim is not None:
        return BrokerSante(mode="simulation")
    connected = getattr(getattr(pub, "client", None), "is_connected", None)
    if callable(connected):
        return BrokerSante(mode="broker", connecte=bool(connected()))
    return BrokerSante(mode="interne")


def _noeuds(s, now: datetime) -> list[NoeudSante]:
    etats = dict(
        s.execute(
            select(m.Actionneur.noeud, func.max(m.EtatActionneur.ts))
            .join(
                m.EtatActionneur,
                (m.EtatActionneur.zone == m.Actionneur.zone_id)
                & (m.EtatActionneur.actionneur == m.Actionneur.type),
            )
            .where(m.EtatActionneur.ts >= now - timedelta(days=7))
            .group_by(m.Actionneur.noeud)
        ).all()
    )
    out = []
    for n in list_noeuds(s, now):
        seen = [utc(t) for t in (n["status_ts"], n["derniere_mesure"], etats.get(n["id"])) if t]
        last = max(seen) if seen else None
        out.append(
            NoeudSante(
                id=n["id"],
                status=n["status"],
                en_ligne=n["status"] == "online",
                dernier_message=last,
                age_s=_age(now, last),
                zones=n["zones"],
            )
        )
    return out


def _tokens_24h(s, now: datetime) -> int:
    j = m.AgentJournal
    total = j.tokens_entree + j.tokens_sortie + j.tokens_cache_lus + j.tokens_cache_ecrits
    since = now - timedelta(hours=24)
    return int(s.scalar(select(func.coalesce(func.sum(total), 0)).where(j.ts >= since)))


def collect(app) -> Health:
    """Everything `GET /api/health` and `GET /metrics` report."""
    now = app.state.clock()
    problemes: list[str] = []
    noeuds: list[NoeudSante] = []
    tokens = cout = None
    try:
        with app.state.sessions() as s:
            s.execute(text("SELECT 1"))
            noeuds = _noeuds(s, now)
            tokens = _tokens_24h(s, now)
            cout = cout_journal(s, now - timedelta(hours=24))
        base = BaseSante(ok=True)
    except Exception as e:  # any driver error: the database is unreachable
        base = BaseSante(ok=False, erreur=f"{type(e).__name__}: {str(e).splitlines()[0][:200]}")
        problemes.append("base de données injoignable")

    broker = _broker(app)
    if broker.connecte is False:
        problemes.append("broker MQTT déconnecté")

    store: SanteStore = app.state.sante
    status = {n.id: n.status for n in noeuds}
    controleur = None
    sc = store.last.get(CONTROLEUR)
    if sc is not None or CONTROLEUR in status:
        controleur = ControleurSante(status=status.get(CONTROLEUR))
        if sc is not None:
            controleur = controleur.model_copy(update=dict(
                ts=sc.ts, age_s=_age(now, sc.ts), depuis=sc.depuis, ticks=sc.ticks,
                erreurs=sc.erreurs, duree_tick_s=sc.duree_tick_s))  # fmt: skip
        if controleur.status == "offline":
            problemes.append("contrôleur hors ligne")
        elif controleur.age_s is not None and controleur.age_s > SANTE_MAX_S:
            problemes.append(f"contrôleur muet depuis {controleur.age_s:.0f} s")

    ingestion = None
    if app.state.ingestor is not None:
        ingestion = IngestionSante(source="processus", **app.state.ingestor.compteurs())
    elif (si := store.last.get(INGESTION)) is not None:
        counts = {k: getattr(si, k) or 0 for k in ("recus", "rejets", "ecrits", "perdus", "file")}
        ingestion = IngestionSante(source="mqtt", ts=si.ts, age_s=_age(now, si.ts), **counts)
        if ingestion.age_s > SANTE_MAX_S:
            problemes.append(f"ingestion muette depuis {ingestion.age_s:.0f} s")
    if ingestion is not None and ingestion.perdus:
        problemes.append(f"ingestion : {ingestion.perdus} lignes perdues")

    simulation = None
    if (runner := app.state.sim) is not None:
        simulation = SimulationSante(en_marche=runner.en_marche, t=runner.clock(),
                                     accel=runner.accel, erreur=runner.erreur)  # fmt: skip
        if not simulation.en_marche:
            erreur = f" : {runner.erreur}" if runner.erreur else ""
            problemes.append(f"simulation arrêtée{erreur}")

    hors_ligne = [n.id for n in noeuds if n.status == "offline" and n.id != CONTROLEUR]
    if hors_ligne:
        problemes.append("nœuds hors ligne : " + ", ".join(hors_ligne))

    agent = app.state.agent
    cfg = getattr(agent, "cfg", None)
    agent_sante = AgentSante(
        disponible=agent is not None,
        modele=getattr(getattr(agent, "llm", None), "modele", None),
        tokens_24h=tokens,
        budget_jour=getattr(cfg, "tokens_jour", None),
        cout_24h_eur=round(cout["eur"], 4) if cout else None,
        tokens_sans_prix=cout["tokens_sans_prix"] if cout else None,
        budget_jour_eur=(getattr(cfg, "budget_eur_jour", 0) or None),
    )
    return Health(ok=not problemes, problemes=problemes, maintenant=now, base=base,
                  broker=broker, noeuds=noeuds, controleur=controleur, ingestion=ingestion,
                  simulation=simulation, agent=agent_sante)  # fmt: skip


@router.get("/health", response_model=Health, responses={503: {"model": Health}})
def health(request: Request) -> JSONResponse:
    h = collect(request.app)
    return JSONResponse(h.model_dump(mode="json"), status_code=200 if h.base.ok else 503)


# --- outside /api: /healthz, /metrics -----------------------------------------------------


@ops.get("/healthz")
def healthz(request: Request) -> JSONResponse:
    """Liveness for systemd and the deployment: the database answers, no detail."""
    try:
        with request.app.state.sessions() as s:
            s.execute(text("SELECT 1"))
    except Exception:
        return JSONResponse(dict(ok=False), status_code=503)
    return JSONResponse(dict(ok=True))


def _metrics_allowed(request: Request) -> bool:
    if not request.app.state.auth.required:
        return True
    if request.client is not None and request.client.host in LOCAL:
        return True
    return user(request) is not None


def _label(v: str) -> str:
    return v.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _num(v: float | int | bool) -> str:
    return str(int(v)) if isinstance(v, bool | int) else repr(float(v))


class _Prom:
    def __init__(self):
        self.lines: list[str] = []

    def metric(self, name: str, kind: str, doc: str, samples) -> None:
        """`samples`: [(labels dict, value)], or a value alone; None values are skipped."""
        if not isinstance(samples, list):
            samples = [({}, samples)]
        samples = [(lab, v) for lab, v in samples if v is not None]
        if not samples:
            return
        self.lines += [f"# HELP {name} {doc}", f"# TYPE {name} {kind}"]
        for labels, v in samples:
            lab = ",".join(f'{k}="{_label(str(x))}"' for k, x in labels.items())
            self.lines.append(f"{name}{{{lab}}} {_num(v)}" if lab else f"{name} {_num(v)}")


def render_metrics(h: Health, stats: HttpStats) -> str:
    p = _Prom()
    p.metric("serreia_sante_ok", "gauge", "Aucun problème signalé par /api/health.", h.ok)
    p.metric("serreia_base_ok", "gauge", "Base de données joignable.", h.base.ok)
    if h.broker.connecte is not None:
        p.metric("serreia_broker_connecte", "gauge", "Client MQTT de l'API connecté.",
                 h.broker.connecte)  # fmt: skip
    p.metric("serreia_noeud_en_ligne", "gauge", "Dernier status du nœud : online.",
             [({"noeud": n.id}, n.en_ligne) for n in h.noeuds])  # fmt: skip
    p.metric("serreia_noeud_age_secondes", "gauge", "Âge du dernier message du nœud.",
             [({"noeud": n.id}, n.age_s) for n in h.noeuds])  # fmt: skip
    if (c := h.controleur) is not None:
        p.metric("serreia_controleur_ticks_total", "counter", "Cycles du contrôleur.", c.ticks)
        p.metric("serreia_controleur_erreurs_total", "counter",
                 "Cycles avec une erreur dans au moins une zone.", c.erreurs)  # fmt: skip
        p.metric("serreia_controleur_duree_tick_secondes", "gauge",
                 "Durée du dernier cycle du contrôleur.", c.duree_tick_s)  # fmt: skip
        p.metric("serreia_controleur_sante_age_secondes", "gauge",
                 "Âge des derniers compteurs du contrôleur.", c.age_s)  # fmt: skip
    if (i := h.ingestion) is not None:
        for k, doc in (("recus", "Messages MQTT valides reçus."),
                       ("rejets", "Messages MQTT invalides rejetés."),
                       ("ecrits", "Lignes écrites en base."),
                       ("perdus", "Lignes abandonnées, tampon plein.")):  # fmt: skip
            p.metric(f"serreia_ingestion_{k}_total", "counter", doc, getattr(i, k))
        p.metric("serreia_ingestion_file", "gauge", "Lignes en attente d'écriture.", i.file)
    if h.simulation is not None:
        p.metric("serreia_simulation_en_marche", "gauge", "Simulation intégrée en marche.",
                 h.simulation.en_marche)  # fmt: skip
    p.metric("serreia_agent_tokens_24h", "gauge", "Tokens de l'agent sur 24 h (journal).",
             h.agent.tokens_24h)  # fmt: skip
    p.metric("serreia_agent_budget_jour", "gauge", "Budget journalier de l'agent (tokens).",
             h.agent.budget_jour)  # fmt: skip
    p.metric("serreia_agent_cout_24h_euros", "gauge", "Coût estimé de l'agent sur 24 h (€).",
             h.agent.cout_24h_eur)  # fmt: skip
    p.metric("serreia_agent_budget_jour_euros", "gauge",
             "Budget journalier de l'agent (€).", h.agent.budget_jour_eur)  # fmt: skip
    with stats.lock:
        requetes = sorted(stats.requetes.items())
        durees = sorted((k, tuple(v)) for k, v in stats.durees.items())
    samples = [({"methode": me, "route": r, "code": c}, n) for (me, r, c), n in requetes]
    p.metric("serreia_http_requetes_total", "counter", "Requêtes HTTP par route et code.", samples)
    if durees:
        name = "serreia_http_duree_secondes"
        p.lines += [f"# HELP {name} Durée des requêtes HTTP par route.", f"# TYPE {name} summary"]
        for (method, route), (n, total) in durees:
            lab = f'methode="{_label(method)}",route="{_label(route)}"'
            p.lines += [f"{name}_sum{{{lab}}} {_num(total)}", f"{name}_count{{{lab}}} {n}"]
    return "\n".join(p.lines) + "\n"


@ops.get("/metrics")
def metrics(request: Request) -> PlainTextResponse:
    if not _metrics_allowed(request):
        raise HTTPException(401, "authentification requise", headers={"WWW-Authenticate": "Bearer"})
    body = render_metrics(collect(request.app), request.app.state.http)
    return PlainTextResponse(body, media_type="text/plain; version=0.0.4; charset=utf-8")
