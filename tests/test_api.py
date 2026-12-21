"""HTTP API (docs/12 §5) for the decisions and the action tree (docs/10): SQLite, in-memory
bus, FastAPI test client."""

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.api.app import create_app
from backend.db import models as m
from backend.ingestion.mqtt_ingest import Ingestor
from backend.traceability import reconcile
from common.mqtt import Decision, Ordre, decision_topic, decode, encode
from edge.publisher import LoopbackBus, LoopbackPublisher

from .backend_utils import T0, seeded_db


def proposal(n=1, expire=T0 + timedelta(hours=2)):
    return Decision(
        id=f"dec-20260715-1000-z1-{n:03d}",
        ts=T0,
        zone="z1",
        niveau=1,
        origine="controller",
        regle={"id": "virus.isolement", "version": 1},
        type="exceptionnelle",
        explication="tomate/virus/mosaique sur z1-A1 → isoler la plante",
        actions=["proposee:plante z1-A1 isolee", "alerte"],
        ordres=[Ordre(cible="plante:z1-A1", action="isolee")],
        statut="proposee",
        expire=expire,
    )


@pytest.fixture
def api():
    _, sessions = seeded_db()
    bus = LoopbackBus()
    clock = {"t": T0 + timedelta(minutes=5)}
    ing = Ingestor(sessions, clock=lambda: clock["t"])
    ing.attach(bus)
    for d in (proposal(1), proposal(2), proposal(3, expire=T0 + timedelta(minutes=1))):
        ing.on_message(decision_topic("z1"), encode(d))
    ing.flush()
    app = create_app(sessions, LoopbackPublisher("backend-api", bus), clock=lambda: clock["t"])
    return TestClient(app), bus, ing, sessions


def published(bus):
    return [decode(t, p) for t, p in bus.log if t.endswith("/decision")]


def test_list_and_record(api):
    client, *_ = api
    rows = client.get("/api/decisions", params={"zone": "z1", "statut": "proposee"}).json()
    assert {r["id"] for r in rows} == {proposal(1).id, proposal(2).id}  # 3 has expired
    assert client.get("/api/decisions", params={"type": "routine"}).json() == []
    rec = client.get(f"/api/decisions/{proposal(1).id}").json()
    assert rec["ordres"] == [Ordre(cible="plante:z1-A1", action="isolee").model_dump(mode="json")]
    assert [a["resultat"] for a in rec["actions_detail"]] == ["proposee", "confirmee"]
    assert rec["preuves"]["vision"] == [] and rec["regle"]["id"] == "virus.isolement"
    assert client.get("/api/decisions/dec-inconnue").status_code == 404


def test_validate_publishes_the_decision_for_the_controller(api):
    client, bus, ing, _ = api
    did = proposal(1).id
    r = client.post(f"/api/decisions/{did}/valider", json={"utilisateur": "leonard"})
    assert r.status_code == 200 and r.json()["statut"] == "validee"
    (msg,) = published(bus)
    assert msg.id == did and msg.statut == "validee" and msg.ordres == proposal(1).ordres
    assert "validée par ui:leonard" in msg.explication
    assert client.post(f"/api/decisions/{did}/valider", json={}).status_code == 409  # answered
    ing.flush()
    assert client.get(f"/api/decisions/{did}").json()["statut"] == "validee"


def test_reject_and_expired(api):
    client, bus, _, _ = api
    did = proposal(2).id
    r = client.post(f"/api/decisions/{did}/rejeter", json={"commentaire": "fausse alerte"})
    assert r.json()["statut"] == "rejetee" and "fausse alerte" in r.json()["explication"]
    assert published(bus)[0].statut == "rejetee"
    rec = client.get(f"/api/decisions/{did}").json()
    assert rec["actions_detail"][0]["resultat"] == "annulee"
    r = client.post(f"/api/decisions/{proposal(3).id}/valider", json={})
    assert r.status_code == 409 and "expiree" in r.json()["detail"]  # marked by reconcile


def test_manual_action(api):
    client, bus, _, _ = api
    body = dict(zone="z1", actionneur="ventilo", action="on", duree_s=600,
                utilisateur="leonard", justification="aérer")  # fmt: skip
    r = client.post("/api/actions/manuelle", json=body)
    assert r.status_code == 200
    (msg,) = published(bus)
    assert msg.type == "manuelle" and msg.niveau == "manuel" and msg.statut == "validee"
    assert msg.expire - msg.ts == timedelta(minutes=5)  # not run hours later (docs/18 M2)
    assert msg.origine == "ui:leonard" and msg.ordres[0].cible == "actionneur:ventilo"
    assert client.get(f"/api/decisions/{msg.id}").json()["statut"] == "validee"
    bad = dict(body, actionneur="pompe_nutri", duree_s=None)  # a pump must be bounded
    assert client.post("/api/actions/manuelle", json=bad).status_code == 422
    assert client.post("/api/actions/manuelle", json=dict(body, zone="z9")).status_code == 404


def test_manual_action_without_answer_expires(api):
    """Controller stopped or cut from the server: the order does not stay `validee`."""
    client, bus, _, sessions = api
    body = dict(zone="z1", actionneur="ventilo", action="on", duree_s=600, justification="aérer")
    did = client.post("/api/actions/manuelle", json=body).json()["id"]
    (msg,) = published(bus)

    def statut_at(now) -> str:
        with sessions.begin() as s:
            reconcile(s, now)
            return s.get(m.Decision, did).statut

    assert statut_at(msg.expire + timedelta(seconds=30)) == "validee"  # the answer may be coming
    assert statut_at(msg.expire + timedelta(minutes=1)) == "expiree"
    with sessions() as s:
        acts = s.scalars(select(m.Action).where(m.Action.decision_id == did))
        assert {a.resultat for a in acts} <= {"annulee"}
    # The bridge was cut, the controller did run it in time: its answer still counts.
    ing = Ingestor(sessions, clock=lambda: msg.expire + timedelta(hours=1))
    done = msg.model_copy(update=dict(statut="executee"))
    ing.on_message(decision_topic("z1"), encode(done))
    ing.close()
    assert client.get(f"/api/decisions/{did}").json()["statut"] in ("executee", "terminee")


def test_tree(api):
    client, *_ = api
    tree = client.get("/api/actions/arbre", params={"zone": "z1"}).json()
    (z1,) = tree["children"]
    (group,) = z1["children"]
    assert group["id"] == "z1/exceptionnelle" and len(group["children"]) == 3


def test_read_only_api():
    _, sessions = seeded_db()
    client = TestClient(create_app(sessions))
    assert client.get("/api/decisions").status_code == 200
    r = client.post("/api/actions/manuelle", json=dict(zone="z1", actionneur="led", action="off",
                                                   justification="x"))  # fmt: skip
    assert r.status_code == 503


# --- docs/18 A3 ---------------------------------------------------------------------------


def test_two_simultaneous_validations_publish_once(tmp_path):
    """Two users click at the same time: one 200, one 409, a single message."""
    import threading
    from concurrent.futures import ThreadPoolExecutor

    _, sessions = seeded_db(f"sqlite:///{tmp_path / 'serre.db'}")
    bus = LoopbackBus()
    now = T0 + timedelta(minutes=5)
    ing = Ingestor(sessions, clock=lambda: now)
    ing.on_message(decision_topic("z1"), encode(proposal(1)))
    ing.close()
    app = create_app(sessions, LoopbackPublisher("backend-api", bus), clock=lambda: now)
    start = threading.Barrier(2)

    def click(action):
        client = TestClient(app)
        start.wait()
        return client.post(f"/api/decisions/{proposal(1).id}/{action}", json={}).status_code

    with ThreadPoolExecutor(2) as pool:
        codes = sorted(pool.map(click, ("valider", "rejeter")))
    assert codes == [200, 409] and len(published(bus)) == 1


def test_answer_of_the_controller_during_the_validation_is_kept(tmp_path):
    """The controller executes as soon as it is told: the status is already committed, and
    its `executee` is not overwritten by the end of the request."""
    _, sessions = seeded_db(f"sqlite:///{tmp_path / 'serre.db'}")
    bus = LoopbackBus()
    now = T0 + timedelta(minutes=5)
    ing = Ingestor(sessions, clock=lambda: now)
    ing.on_message(decision_topic("z1"), encode(proposal(1)))
    ing.close()
    seen = []

    class Controller(LoopbackPublisher):
        def publish(self, topic, message):
            super().publish(topic, message)
            if isinstance(message, str):  # node status
                return
            with sessions() as s:
                seen.append(s.get(m.Decision, message.id).statut)
            done = message.model_copy(update={"statut": "executee"})
            ing.on_message(topic, encode(done))
            ing.flush()

    app = create_app(sessions, Controller("backend-api", bus), clock=lambda: now)
    r = TestClient(app).post(f"/api/decisions/{proposal(1).id}/valider", json={})
    assert r.status_code == 200 and seen == ["validee"]
    with sessions() as s:
        assert s.get(m.Decision, proposal(1).id).statut in ("executee", "terminee")
