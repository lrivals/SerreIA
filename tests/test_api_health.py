"""Health and metrics (docs/18 A5): `GET /api/health`, `GET /healthz`, `GET /metrics`, the
`X-Request-ID`, and the counters of the controller on `serre/pi-controller/sante`."""

import re
import sqlite3
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from common.mqtt import (
    TOPIC_POLICY,
    Sante,
    SensorReading,
    TopicKind,
    decode,
    encode,
    parse_topic,
    sante_topic,
    sensor_topic,
    status_topic,
)
from edge.controller.service import NODE as CONTROLLER
from edge.controller.service import Controller
from edge.publisher import LoopbackBus, LoopbackPublisher

from .api_utils import make_api
from .backend_utils import T0
from .controller_utils import NOON, greenhouse
from .test_api_auth_live import login

NOW = T0 + timedelta(minutes=5)


def healthy_api(tmp_path, password=None):
    api = make_api(tmp_path, password=password, now=NOW)
    api.client.app.state.ingestor = api.ing  # as with --mqtt sim: same process
    api.send(status_topic("esp32-01"), "online")
    api.send(status_topic(CONTROLLER), "online")
    reading = SensorReading(ts=NOW - timedelta(seconds=30), noeud="esp32-01", valeur=21.5,
                            unite="°C", qualite="ok")  # fmt: skip
    api.send(sensor_topic("z1", "temperature"), reading)
    sante = Sante(ts=NOW - timedelta(seconds=8), depuis=T0, ticks=30, erreurs=1, duree_tick_s=0.02)
    api.bus.publish(sante_topic(CONTROLLER), encode(sante))
    return api


def failing_sessions():
    def connect():
        raise sqlite3.OperationalError("base arrêtée")

    return sessionmaker(create_engine("sqlite://", creator=connect))


# --- GET /api/health -----------------------------------------------------------------------


def test_health_reports_every_part(tmp_path):
    api = healthy_api(tmp_path)
    r = api.client.get("/api/health")
    assert r.status_code == 200, r.text
    h = r.json()
    assert h["ok"] is True and h["problemes"] == []
    assert h["base"] == {"ok": True, "erreur": None}
    assert h["broker"] == {"mode": "interne", "connecte": None}  # in-memory bus of the tests
    noeuds = {n["id"]: n for n in h["noeuds"]}
    assert noeuds["esp32-01"]["en_ligne"] is True
    assert noeuds["esp32-01"]["age_s"] == pytest.approx(0, abs=1)  # status received at NOW
    assert noeuds["esp32-02"]["status"] is None and noeuds["esp32-02"]["en_ligne"] is False
    c = h["controleur"]
    assert c["status"] == "online" and c["ticks"] == 30 and c["erreurs"] == 1
    assert c["age_s"] == pytest.approx(8) and c["duree_tick_s"] == pytest.approx(0.02)
    i = h["ingestion"]
    assert i["source"] == "processus" and i["recus"] == i["ecrits"] == 4  # + the API's status
    assert i["perdus"] == 0 and i["file"] == 0 and i["rejets"] == 0
    assert h["simulation"] is None
    assert h["agent"] == {
        "disponible": False,
        "modele": None,
        "tokens_24h": 0,
        "budget_jour": None,
        "cout_24h_eur": 0.0,
        "tokens_sans_prix": 0,
        "budget_jour_eur": None,
    }


def test_health_gives_the_cost_of_the_agent_in_euros(tmp_path, monkeypatch):
    """docs/18 G3: cost over 24 h of the logged tokens, priced per model, in euros."""
    from types import SimpleNamespace

    from backend.agent.config import AgentConfig
    from backend.db import models as m

    monkeypatch.setenv("SERREIA_USD_EUR", "0.5")
    api = healthy_api(tmp_path)
    app = api.client.app
    app.state.agent = SimpleNamespace(cfg=AgentConfig(budget_eur_jour=4.0),
                                      llm=SimpleNamespace(modele="claude-sonnet-5-5"))  # fmt: skip
    rows = [  # (age, model, input, output, cache read)
        (timedelta(hours=1), "claude-sonnet-5-5", 1_000_000, 100_000, 2_000_000),  # 3,2 $
        (timedelta(hours=2), "claude-opus-5-5-20261101", 0, 50_000, 0),  # dated id: 1 $
        (timedelta(hours=3), "scripted", 400, 100, 0),  # no price
        (timedelta(hours=30), "claude-opus-5-5", 1_000_000, 0, 0),  # older than 24 h
    ]
    with app.state.sessions.begin() as s:
        for age, modele, entree, sortie, lus in rows:
            s.add(m.AgentJournal(conversation_id="c", ts=NOW - age, type="assistant",
                                 contenu={}, modele=modele, tokens_entree=entree,
                                 tokens_sortie=sortie, tokens_cache_lus=lus))  # fmt: skip
    a = api.client.get("/api/health").json()["agent"]
    assert a["cout_24h_eur"] == pytest.approx(2.1) and a["tokens_sans_prix"] == 500
    assert a["budget_jour_eur"] == 4.0 and a["modele"] == "claude-sonnet-5-5"
    text = api.client.get("/metrics").text
    assert "serreia_agent_cout_24h_euros 2.1" in text
    assert "serreia_agent_budget_jour_euros 4" in text


def test_health_lists_the_problems(tmp_path):
    api = healthy_api(tmp_path)
    api.client.app.state.ingestor = None  # ingestion in its own process: counters by MQTT
    old = Sante(ts=NOW - timedelta(minutes=5), depuis=T0, recus=10, rejets=0, ecrits=10,
                perdus=4, file=0)  # fmt: skip
    api.bus.publish(sante_topic("backend-ingestion"), encode(old))
    api.at(NOW + timedelta(minutes=2))  # controller counters 2 min old
    api.send(status_topic("esp32-02"), "offline")
    r = api.client.get("/api/health")
    assert r.status_code == 200  # the database answers
    h = r.json()
    assert h["ok"] is False
    assert h["ingestion"]["source"] == "mqtt" and h["ingestion"]["perdus"] == 4
    assert any(p.startswith("contrôleur muet depuis 128 s") for p in h["problemes"])
    assert "ingestion muette depuis 420 s" in h["problemes"]
    assert "ingestion : 4 lignes perdues" in h["problemes"]
    assert "nœuds hors ligne : esp32-02" in h["problemes"]
    api.send(status_topic(CONTROLLER), "offline")
    assert "contrôleur hors ligne" in api.client.get("/api/health").json()["problemes"]


def test_health_without_ingestion_counters_is_null(tmp_path):
    api = make_api(tmp_path, now=NOW)
    h = api.client.get("/api/health").json()
    assert h["ingestion"] is None and h["controleur"] is None


def test_database_down_gives_503(tmp_path):
    api = healthy_api(tmp_path)
    api.client.app.state.sessions = failing_sessions()
    r = api.client.get("/api/health")
    assert r.status_code == 503
    h = r.json()
    assert h["ok"] is False and h["base"]["ok"] is False
    assert "base arrêtée" in h["base"]["erreur"]
    assert h["problemes"][0] == "base de données injoignable"
    assert h["controleur"]["ticks"] == 30  # what does not need the database is still there
    r = api.client.get("/healthz")
    assert r.status_code == 503 and r.json() == {"ok": False}


def test_healthz_without_token_and_health_with_it(tmp_path):
    api = healthy_api(tmp_path, password="tomate")
    c = api.client
    assert c.get("/api/health").status_code == 401  # internal data: the session token
    r = c.get("/healthz")
    assert r.status_code == 200 and r.json() == {"ok": True}  # systemd, deploy.sh
    assert c.get("/api/health", headers=login(c)).json()["ok"] is True


# --- GET /metrics --------------------------------------------------------------------------

SAMPLE = re.compile(r'^([a-zA-Z_:][a-zA-Z0-9_:]*)(\{([a-z_]+="(\\.|[^"\\])*",?)*\})? (\S+)$')


def parse_prometheus(body: str) -> dict[str, dict]:
    """Families of the text format: TYPE declared before the samples, values parseable."""
    families: dict[str, dict] = {}
    for line in body.strip().splitlines():
        if line.startswith("# HELP "):
            continue
        if line.startswith("# TYPE "):
            _, _, name, kind = line.split(" ")
            assert name not in families, f"TYPE répété : {name}"
            assert kind in ("counter", "gauge", "summary", "histogram", "untyped")
            families[name] = dict(type=kind, samples=[])
            continue
        match = SAMPLE.match(line)
        assert match, f"ligne illisible : {line!r}"
        name = match.group(1)
        base = re.sub(r"_(sum|count)$", "", name)
        family = families.get(name) or families.get(base)
        assert family is not None, f"pas de # TYPE pour {name}"
        float(match.group(5))
        family["samples"].append(line)
    return families


def test_metrics_in_prometheus_text_format(tmp_path):
    api = healthy_api(tmp_path)
    api.client.get("/api/zones")
    api.client.get("/api/zones/z1/plan")
    r = api.client.get("/metrics")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain; version=0.0.4")
    families = parse_prometheus(r.text)
    assert families["serreia_ingestion_recus_total"]["type"] == "counter"
    assert families["serreia_ingestion_recus_total"]["samples"] == [
        "serreia_ingestion_recus_total 4"
    ]
    for name in ("rejets", "ecrits", "perdus"):
        assert f"serreia_ingestion_{name}_total" in families
    assert (
        "serreia_controleur_ticks_total 30" in families["serreia_controleur_ticks_total"]["samples"]
    )
    assert families["serreia_http_duree_secondes"]["type"] == "summary"
    text = r.text
    # Route templates, not raw paths: bounded label values.
    plan = 'methode="GET",route="/api/zones/{zid}/plan"'
    assert f"serreia_http_duree_secondes_count{{{plan}}} 1" in text
    assert 'serreia_http_requetes_total{methode="GET",route="/api/zones",code="200"} 1' in text
    assert 'serreia_noeud_en_ligne{noeud="esp32-01"} 1' in text
    assert "serreia_base_ok 1" in text and "serreia_agent_tokens_24h 0" in text
    api.client.get("/n/importe/quoi")  # unknown path: one label for all
    assert 'route="autre",code="404"' in api.client.get("/metrics").text


def test_metrics_open_from_the_machine_only(tmp_path):
    api = healthy_api(tmp_path, password="tomate")
    c = api.client  # client host "testclient": not local
    assert c.get("/metrics").status_code == 401
    assert c.get("/metrics", headers=login(c)).status_code == 200
    local = TestClient(c.app, client=("127.0.0.1", 40000))
    assert local.get("/metrics").status_code == 200
    assert local.get("/api/health").status_code == 401  # only /metrics is open locally


# --- X-Request-ID --------------------------------------------------------------------------


def test_request_id_header(tmp_path):
    api = make_api(tmp_path, now=NOW)
    c = api.client
    rid = c.get("/api/zones").headers["x-request-id"]
    assert re.fullmatch(r"[0-9a-f]{32}", rid)
    assert c.get("/api/zones").headers["x-request-id"] != rid  # one per request
    assert c.get("/api/zones", headers={"X-Request-ID": "abc-123"}).headers["x-request-id"] \
        == "abc-123"  # fmt: skip
    bad = c.get("/api/zones", headers={"X-Request-ID": "pas bon\\"}).headers["x-request-id"]
    assert re.fullmatch(r"[0-9a-f]{32}", bad)
    assert "x-request-id" in c.get("/api/inconnue").headers  # errors too


# --- counters of the controller --------------------------------------------------------------


def test_sante_topic_in_the_contract():
    assert sante_topic(CONTROLLER) == "serre/pi-controller/sante"
    parsed = parse_topic("serre/pi-controller/sante")
    assert parsed.kind is TopicKind.SANTE and parsed.scope == CONTROLLER
    assert TOPIC_POLICY[TopicKind.SANTE].retain
    with pytest.raises(ValueError):
        sante_topic("pas/un/id")
    with pytest.raises(ValueError):
        decode("serre/pi-controller/sante", b'{"ts": "2026-07-15T10:00:00Z"}')  # no `depuis`
    # The status the actuator nodes read stays the bare string (docs/18 C4).
    assert decode(status_topic(CONTROLLER), b"online") == "online"


def test_controller_counts_its_ticks(monkeypatch):
    bus = LoopbackBus()
    ctl = Controller(greenhouse(), LoopbackPublisher(CONTROLLER, bus))
    first = ctl.sante(NOON)
    assert first.ticks == 0 and first.erreurs == 0 and first.duree_tick_s is None
    ctl.tick(NOON)
    ctl.tick(NOON + timedelta(seconds=10))
    monkeypatch.setattr(ctl.rules, "evaluate", lambda ctx: 1 / 0)
    ctl.tick(NOON + timedelta(seconds=20))
    s = ctl.sante(NOON + timedelta(seconds=20))
    assert (s.ticks, s.erreurs) == (3, 1)
    assert s.depuis == NOON and s.duree_tick_s > 0
    # Published retained on its own topic: decoded, kept for late subscribers.
    LoopbackPublisher(CONTROLLER, bus).publish(sante_topic(CONTROLLER), s)
    assert decode(sante_topic(CONTROLLER), bus.retained[sante_topic(CONTROLLER)]) == s
    assert bus.retained[status_topic(CONTROLLER)] == b"online"


def test_simulation_in_the_health(tmp_path):
    from backend.api.app import Settings, create_app
    from backend.api.sim import SimRunner

    from .backend_utils import seeded_db

    _, sessions = seeded_db()
    runner = SimRunner(sessions, prefill_h=0.0)
    try:
        app = create_app(sessions, runner.publisher, clock=runner.clock, sim=runner,
                         settings=Settings(secret=tmp_path / "k", frontend=None))  # fmt: skip
        c = TestClient(app)
        h = c.get("/api/health").json()
        assert h["broker"]["mode"] == "simulation"
        assert h["simulation"]["en_marche"] is False  # thread not started
        assert "simulation arrêtée" in h["problemes"]
        assert h["ingestion"]["source"] == "processus"
        while runner.controller.ticks == 0:
            runner.sim.step()
        runner._sante()
        assert c.get("/api/health").json()["controleur"]["ticks"] == runner.controller.ticks
    finally:
        runner.sim.close()
        runner.ingestor.close()


def test_dead_simulation_is_reported(tmp_path):
    """docs/18 A7: a simulation thread that dies puts the health in error, sends `sim_arrete`
    on the WS (live, then to every new client) and, with `--sim-fatal`, stops the API."""
    from backend.api.__main__ import fatal_on_stop
    from backend.api.app import Settings, create_app
    from backend.api.sim import SimRunner

    from .backend_utils import seeded_db

    _, sessions = seeded_db()
    runner = SimRunner(sessions, prefill_h=0.0)

    def broken_step():
        raise RuntimeError("modèle divergent")

    runner.sim.step = broken_step
    kills = []
    fatal_on_stop(runner, kill=lambda: kills.append(1))
    runner.on_stop.insert(0, lambda erreur: 1 / 0)  # a failing callback does not stop the others
    try:
        app = create_app(sessions, runner.publisher, clock=runner.clock, sim=runner,
                         settings=Settings(secret=tmp_path / "k", frontend=None))  # fmt: skip
        c = TestClient(app)
        arrete = dict(kind="sim_arrete", zone=None, subject=None,
                      payload={"erreur": "RuntimeError: modèle divergent"})  # fmt: skip
        with c.websocket_connect("/ws/live") as ws:
            runner.start()
            runner.thread.join(timeout=5)
            assert ws.receive_json() == arrete
        assert not runner.en_marche and kills == [1]
        h = c.get("/api/health")
        assert h.status_code == 200 and h.json()["ok"] is False
        assert "simulation arrêtée : RuntimeError: modèle divergent" in h.json()["problemes"]
        assert h.json()["simulation"]["erreur"] == "RuntimeError: modèle divergent"
        with c.websocket_connect("/ws/live") as ws:  # came after: told at once
            assert ws.receive_json() == arrete
    finally:
        runner.sim.close()
        runner.ingestor.close()


def test_sim_fatal_needs_the_simulation(monkeypatch):
    from backend.api.__main__ import main

    monkeypatch.setattr("sys.argv", ["backend.api", "--mqtt", "none", "--sim-fatal"])
    with pytest.raises(SystemExit) as e:
        main()
    assert e.value.code == 2
