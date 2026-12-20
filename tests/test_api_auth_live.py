"""Authentication of the API, of the uploads and of `WS /ws/live` (docs/12 §1, docs/18 A2),
the relay of the bus and the built front (docs/12 §3)."""

import base64
import json
import logging
import time
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from backend.api.app import Settings, create_app
from backend.api.live import UNAUTHORIZED
from backend.api.sim import QueuedPublisher
from backend.live.bridge import event
from common.mqtt import Detection, SensorReading, VisionResult, decode, encode, sensor_topic

from .api_utils import make_api
from .backend_utils import T0, seeded_db


def login(c, password="tomate", user="lea") -> dict:
    r = c.post("/api/auth/login", json={"mot_de_passe": password, "utilisateur": user})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['jeton']}"}


def test_whole_api_needs_a_token(tmp_path):
    api = make_api(tmp_path, password="tomate")
    c = api.client
    assert c.get("/api/auth").json() == {"requise": True, "utilisateur": None}
    assert c.get("/api/zones").status_code == 401  # reads are protected too (docs/18 A2)
    assert c.get("/api/zones").headers["www-authenticate"] == "Bearer"
    assert c.post("/api/zones", json={"nom": "x"}).status_code == 401
    assert c.post("/api/auth/login", json={"mot_de_passe": "patate"}).status_code == 401
    h = login(c)
    assert c.get("/api/auth", headers=h).json()["utilisateur"] == "lea"
    assert c.get("/api/zones", headers=h).status_code == 200
    assert c.post("/api/zones", json={"nom": "x"}, headers=h).status_code == 201
    # The user of the session signs the manual orders.
    r = c.post(
        "/api/actions/manuelle",
        headers=h,
        json=dict(
            zone="z1",
            actionneur="ventilo",
            action="on",
            duree_s=60,
            justification="test",
            utilisateur="quelquun",
        ),
    )
    assert r.json()["origine"] == "ui:lea"
    # The session token is accepted in ?jeton= by the images only (an <img> has no header).
    jeton = h["Authorization"].split()[1]
    assert c.get("/api/zones", params={"jeton": jeton}).status_code == 401
    assert c.get("/api/images/img-1", params={"jeton": jeton}).status_code == 404
    assert c.get("/api/images/img-1").status_code == 401
    assert c.post("/api/auth/logout", headers=h).status_code == 200
    assert c.post("/api/zones", json={"nom": "y"}, headers=h).status_code == 401
    assert c.get("/api/zones", headers=h).status_code == 401
    assert c.post("/api/auth/logout").status_code == 200  # without a token: nothing to do
    # Without a password, everything is open, as before.
    open_api = make_api(tmp_path / "b")
    assert open_api.client.get("/api/auth").json() == {"requise": False, "utilisateur": None}
    assert open_api.client.get("/api/zones").status_code == 200
    assert open_api.client.post("/api/zones", json={"nom": "x"}).status_code == 201
    assert not (tmp_path / "b" / "ui_secret.key").exists()  # no secret in open mode


def test_tokens_are_signed_expire_and_survive_a_restart(tmp_path):
    api = make_api(tmp_path, password="tomate")
    h = login(api.client)
    jeton = h["Authorization"].split()[1]
    secret = tmp_path / "ui_secret.key"
    assert secret.is_file() and secret.stat().st_mode & 0o077 == 0
    # Another API on the same secret (a restart) knows the token.
    restarted = make_api(tmp_path, password="tomate")
    assert restarted.client.get("/api/zones", headers=h).status_code == 200
    # Forged: another user with the old signature, or a signature changed.
    body, sig = jeton.split(".")
    payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    forged = base64.urlsafe_b64encode(json.dumps(dict(payload, u="admin")).encode()).decode()
    for bad in (f"{forged.rstrip('=')}.{sig}", f"{body}.{sig[:-2]}AA", "n'importe.quoi", body):
        r = restarted.client.get("/api/zones", headers={"Authorization": f"Bearer {bad}"})
        assert r.status_code == 401, bad
    # A new password logs everyone out (it is part of the key).
    changed = make_api(tmp_path, password="courgette")
    assert changed.client.get("/api/zones", headers=h).status_code == 401
    # Expired after 7 days.
    api.at(api.clock["t"] + timedelta(days=7, seconds=1))
    assert api.client.get("/api/zones", headers=h).status_code == 401


def test_login_rate_limit(tmp_path, caplog):
    api = make_api(tmp_path, password="tomate")
    c = api.client
    with caplog.at_level(logging.WARNING, logger="backend.api.auth"):
        for _ in range(5):
            assert c.post("/api/auth/login", json={"mot_de_passe": "x"}).status_code == 401
        r = c.post("/api/auth/login", json={"mot_de_passe": "tomate"})
    assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1
    assert sum("échec de connexion" in m for m in caplog.messages) == 5
    # The window slides: a minute later, the login works again.
    auth = c.app.state.auth
    auth.monotonic = lambda: time.monotonic() + 61
    login(c)


def test_upload_token(tmp_path):
    api = make_api(tmp_path, password="tomate", upload_token="pi-secret")
    c = api.client
    up = upload_body(b"\xff\xd8\xff\xe0fake-jpeg")
    assert c.post("/api/images", json=up).status_code == 401
    assert c.post("/api/images", json=up, headers=login(c)).status_code == 401  # dedicated
    bad = {"Authorization": "Bearer pas-le-bon"}
    assert c.post("/api/images", json=up, headers=bad).status_code == 401
    pi = {"Authorization": "Bearer pi-secret"}
    assert c.post("/api/images", json=up, headers=pi).status_code == 201
    # The upload token opens nothing else.
    assert c.get("/api/zones", headers=pi).status_code == 401
    # Without an upload token, the upload follows the other writes: a session token.
    no_token = make_api(tmp_path / "b", password="tomate")
    assert no_token.client.post("/api/images", json=up).status_code == 401
    r = no_token.client.post("/api/images", json=up, headers=login(no_token.client))
    assert r.status_code == 201
    # Without password nor upload token: open, as before.
    assert make_api(tmp_path / "c").client.post("/api/images", json=up).status_code == 201


def test_upload_checks_type_and_quota(tmp_path):
    api = make_api(tmp_path, images_quota=600)
    c = api.client
    png = b"\x89PNG\r\n\x1a\n" + b"\0" * 32
    assert c.post("/api/images", json=upload_body(png, "img-p")).status_code == 201
    r = c.get("/api/images/img-p")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png" and r.content == png
    for bad in (b"GIF89a", b"\xff\xd8", b"<svg/>", b"\x89PNG"):
        r = c.post("/api/images", json=upload_body(bad, "img-x"))
        assert r.status_code == 422 and "JPEG ou PNG" in r.json()["detail"], bad
    big = b"\xff\xd8\xff" + b"\0" * 400
    r = c.post("/api/images", json=upload_body(big, "img-big"))
    assert r.status_code == 507 and "quota" in r.json()["detail"]
    assert not list((tmp_path / "images").rglob("img-big*"))


def upload_body(image: bytes, image_id: str = "img-1") -> dict:
    det = Detection(bbox=(0.1, 0.1, 0.5, 0.5), espece="tomate", espece_conf=0.9, sante="sain",
                    sante_conf=0.9, classe="tomate/saine", classe_conf=0.9)  # fmt: skip
    v = VisionResult(ts=T0, camera="cam-z1-a", image_id=image_id, modele="clf",
                     detections=[det], score_anomalie=0.1, surface_verte_px=10)  # fmt: skip
    return {"resultat": v.model_dump(mode="json"), "jpeg_b64": base64.b64encode(image).decode()}


def test_live_needs_a_token_with_a_password(tmp_path):
    api = make_api(tmp_path, password="tomate")
    c = api.client
    for url in ("/ws/live", "/ws/live?jeton=faux.jeton"):
        with c.websocket_connect(url) as ws, pytest.raises(WebSocketDisconnect) as e:
            ws.receive_json()
        assert e.value.code == UNAUTHORIZED
    jeton = login(c)["Authorization"].split()[1]
    r = SensorReading(ts=T0, noeud="esp32-01", valeur=21.5, unite="°C", qualite="ok")
    with c.websocket_connect(f"/ws/live?jeton={jeton}") as ws:
        api.bus.publish(sensor_topic("z1", "temperature"), encode(r))
        assert ws.receive_json()["kind"] == "capteur"
    # Expired: refused too.
    api.at(api.clock["t"] + timedelta(days=8))
    with c.websocket_connect(f"/ws/live?jeton={jeton}") as ws, pytest.raises(WebSocketDisconnect):
        ws.receive_json()


def test_live_relays_the_bus(tmp_path):
    api = make_api(tmp_path)
    r = SensorReading(ts=T0, noeud="esp32-01", valeur=21.5, unite="°C", qualite="ok")
    with api.client.websocket_connect("/ws/live") as ws:
        api.bus.publish(sensor_topic("z1", "temperature"), encode(r))
        api.bus.publish(sensor_topic("z1", "temperature"), b"{not json")  # dropped
        api.bus.publish("serre/esp32-01/status", b"offline")
        e = ws.receive_json()
        assert (e["kind"], e["zone"], e["subject"]) == ("capteur", "z1", "temperature")
        assert decode(
            sensor_topic("z1", "temperature"), SensorReading(**e["payload"]).model_dump_json()
        )
        assert ws.receive_json() == dict(
            kind="status", zone=None, subject="esp32-01", payload="offline"
        )


def test_live_without_bus():
    _, sessions = seeded_db()
    c = TestClient(create_app(sessions, None, settings=Settings(frontend=None)))
    with c.websocket_connect("/ws/live") as ws:
        assert ws.receive_json()["kind"] == "info"
    assert event("serre/z1/capteur/temperature", b"{}") is None


def test_front_is_served(tmp_path):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<div id=root></div>")
    (dist / "assets" / "app.js").write_text("console.log(1)")
    _, sessions = seeded_db()
    c = TestClient(create_app(sessions, None, settings=Settings(frontend=dist)))
    assert c.get("/assets/app.js").text == "console.log(1)"
    assert c.get("/decisions/dec-1").text == "<div id=root></div>"  # client-side route
    assert c.get("/api/inconnue").status_code == 404
    assert c.get("/../../etc/passwd").text == "<div id=root></div>"
    assert c.get("/api/zones").status_code == 200


def test_sim_publisher_queues_the_api_messages():
    class Runner:
        def __init__(self):
            import queue

            self.inbox = queue.Queue()

    runner = Runner()
    QueuedPublisher(runner).publish("serre/z1/decision", {"x": 1})
    assert runner.inbox.get_nowait() == ("serre/z1/decision", {"x": 1})


def test_logout_survives_a_restart(tmp_path, caplog):
    api = make_api(tmp_path, password="tomate")
    h, other = login(api.client), login(api.client, user="b")
    assert api.client.post("/api/auth/logout", headers=h).status_code == 200
    path = tmp_path / "ui_revoques.json"
    assert path.is_file() and path.stat().st_mode & 0o077 == 0
    jeton = h["Authorization"].split()[1]
    assert jeton not in path.read_text()  # only a digest is stored
    # A restart on the same secret keeps the logout; the other session still works.
    restarted = make_api(tmp_path, password="tomate")
    assert restarted.client.get("/api/zones", headers=h).status_code == 401
    assert restarted.client.get("/api/zones", headers=other).status_code == 200
    # Expired revocations are purged at the next logout.
    restarted.at(restarted.clock["t"] + timedelta(days=7, seconds=1))
    fresh = login(restarted.client)
    restarted.client.post("/api/auth/logout", headers=fresh)
    assert len(json.loads(path.read_text())) == 1
    # An unreadable file is logged and ignored: the API still starts and logs in.
    path.write_text("{pas du json")
    broken = make_api(tmp_path, password="tomate")
    with caplog.at_level(logging.ERROR, logger="backend.api.auth"):
        assert broken.client.get("/api/zones", headers=other).status_code == 200
    assert any("révocations illisibles" in m for m in caplog.messages)


def test_client_ip_behind_a_local_proxy(tmp_path):
    """docs/18 A2: behind Caddy or tailscale serve on the Pi (connection from 127.0.0.1), the
    login rate limit and the local access to /metrics use the IP of X-Forwarded-For, as
    uvicorn does with the options of backend.api.__main__.http_options."""
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

    from backend.api.__main__ import http_options
    from backend.settings import Reglages

    opts = http_options(Reglages())
    assert opts == {"proxy_headers": True, "forwarded_allow_ips": "127.0.0.1"}
    api = make_api(tmp_path, password="tomate")
    proxied = ProxyHeadersMiddleware(api.client.app, trusted_hosts=opts["forwarded_allow_ips"])
    c = TestClient(proxied, client=("127.0.0.1", 50000))

    def via(ip: str) -> dict:
        return {"X-Forwarded-For": ip}

    for _ in range(5):
        r = c.post("/api/auth/login", json={"mot_de_passe": "x"}, headers=via("203.0.113.5"))
        assert r.status_code == 401
    bad = c.post("/api/auth/login", json={"mot_de_passe": "tomate"}, headers=via("203.0.113.5"))
    assert bad.status_code == 429  # this client is throttled, not the proxy itself
    ok = c.post("/api/auth/login", json={"mot_de_passe": "tomate"}, headers=via("203.0.113.6"))
    assert ok.status_code == 200
    # /metrics: a remote client through the proxy is not local, even if it forges the header
    # (the proxy appends the address it sees, the rightmost untrusted one is kept).
    assert c.get("/metrics", headers=via("203.0.113.6")).status_code == 401
    assert c.get("/metrics", headers=via("127.0.0.1, 203.0.113.6")).status_code == 401
    assert c.get("/metrics").status_code == 200  # the machine itself, without a proxy
    # A connection from a host that is not a trusted proxy: its header is ignored.
    direct = TestClient(proxied, client=("192.0.2.9", 50000))
    assert direct.get("/metrics", headers=via("127.0.0.1")).status_code == 401
