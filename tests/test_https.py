"""HTTPS proxy of the UI (docs/18 U6): tools/https.sh and its refusals with a fake `docker`, then
the real Caddy in Docker in front of the API (SERREIA_TEST_HTTPS=1)."""

import json
import os
import shutil
import socket
import ssl
import stat
import subprocess
import threading
import time
import uuid
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
CADDYFILE = ROOT / "backend" / "caddy" / "Caddyfile"
COMPOSE = yaml.safe_load((ROOT / "backend" / "docker-compose.yml").read_text())
PASSWORD = "mot-de-passe-de-test"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_service_is_optional_and_reaches_the_api_on_the_loopback():
    svc = COMPOSE["services"]["https"]
    assert svc["profiles"] == ["https"] and svc["network_mode"] == "host"
    assert "reverse_proxy 127.0.0.1:" in CADDYFILE.read_text()
    for name in ("SERREIA_HTTPS_HOTE", "SERREIA_HTTPS_PORT", "SERREIA_API_PORT"):
        assert name in svc["environment"] and "{$" + name in CADDYFILE.read_text()


@pytest.fixture
def lance(tmp_path):
    """tools/https.sh on a copy of the tree, `docker` replaced by a script that logs its calls."""
    (tmp_path / "tools").mkdir()
    (tmp_path / "backend" / "caddy").mkdir(parents=True)
    shutil.copy(ROOT / "tools" / "https.sh", tmp_path / "tools")
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    docker = bin_ / "docker"
    docker.write_text('#!/bin/sh\necho "$SERREIA_HTTPS_HOTE $*" >> "$DOCKER_LOG"\n')
    docker.chmod(docker.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "docker.log"

    def run(*args, port: int):
        env = os.environ | {"PATH": f"{bin_}:{os.environ['PATH']}", "DOCKER_LOG": str(log),
                            "SERREIA_API_PORT": str(port)}  # fmt: skip
        r = subprocess.run([tmp_path / "tools" / "https.sh", *args], env=env,
                           capture_output=True, text=True, timeout=30)  # fmt: skip
        return r, log.read_text() if log.exists() else ""

    return run


@pytest.fixture
def api_code():
    """A fake API answering every GET with the code it is given."""
    servers = []

    def start(code: int) -> int:
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(code)
                self.end_headers()

            def log_message(self, *args):
                pass

        srv = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        servers.append(srv)
        return srv.server_port

    yield start
    for srv in servers:
        srv.shutdown()


def test_refused_without_api_or_without_password(lance, api_code):
    r, calls = lance("up", port=free_port())
    assert r.returncode == 1 and "API absente" in r.stderr and not calls
    r, calls = lance("up", port=api_code(200))
    assert r.returncode == 1 and "SERREIA_UI_PASSWORD" in r.stderr and not calls


def test_up_with_a_password_starts_only_the_proxy(lance, api_code):
    r, calls = lance("up", "serre.lan", port=api_code(401))
    assert r.returncode == 0, r.stderr
    assert "https://serre.lan:8443" in r.stdout and "racine.crt" in r.stdout
    up = calls.splitlines()[0]
    assert up.startswith("serre.lan compose") and up.endswith("up -d --no-deps https")
    r, _ = lance("autre", port=1)
    assert r.returncode == 2


# --- the real Caddy ----------------------------------------------------------------------


@pytest.fixture(scope="module")
def proxy(tmp_path_factory):
    """(host, port, SSL context trusting its CA) of Caddy in front of the API with a password."""
    if os.environ.get("SERREIA_TEST_HTTPS") != "1":
        pytest.skip("SERREIA_TEST_HTTPS=1 pour lancer Caddy dans Docker")
    import uvicorn

    from backend.api.__main__ import http_options
    from backend.api.app import Settings, create_app
    from backend.settings import Reglages
    from edge.publisher import LoopbackBus, LoopbackPublisher

    from .backend_utils import seeded_db

    tmp = tmp_path_factory.mktemp("https")
    now = datetime(2026, 7, 14, 10, 0, tzinfo=UTC)
    _, sessions = seeded_db(f"sqlite:///{tmp / 'serre.db'}", now)
    pub = LoopbackPublisher("backend-api", LoopbackBus())
    reglages = Settings(password=PASSWORD, secret=tmp / "ui.key", images=tmp / "images")
    app = create_app(sessions, pub, clock=lambda: now, settings=reglages)
    api_port, port, name = free_port(), free_port(), f"serreia-https-{uuid.uuid4().hex[:8]}"
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=api_port, **http_options(Reglages()))
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    host = "127.0.0.2"  # an IP address, not the default name: no SNI sent
    try:
        subprocess.run(
            ["docker", "run", "-d", "--name", name, "--network", "host",
             "-e", f"SERREIA_HTTPS_HOTE={host}", "-e", f"SERREIA_HTTPS_PORT={port}",
             "-e", f"SERREIA_API_PORT={api_port}",
             "-v", f"{CADDYFILE}:/etc/caddy/Caddyfile:ro", COMPOSE["services"]["https"]["image"]],
            check=True, capture_output=True)  # fmt: skip
        ca, deadline = tmp / "racine.crt", time.monotonic() + 30
        while True:
            root = f"{name}:/data/caddy/pki/authorities/local/root.crt"
            subprocess.run(["docker", "cp", root, ca], capture_output=True, check=False)
            try:
                ctx = ssl.create_default_context(cafile=str(ca))
                _get(host, port, ctx, "/healthz")
                break
            except (OSError, ssl.SSLError) as e:
                if time.monotonic() > deadline:
                    logs = subprocess.run(["docker", "logs", name], capture_output=True, text=True)
                    pytest.fail(f"proxy absent ({e}) : {logs.stderr[-2000:]}")
                time.sleep(0.3)
        yield host, port, ctx
    finally:
        subprocess.run(["docker", "rm", "-f", "-v", name], capture_output=True, check=False)
        server.should_exit = True
        thread.join(timeout=10)


def _get(host, port, ctx, path, method="GET", body=None, headers=None):
    from http.client import HTTPSConnection

    c = HTTPSConnection(host, port, context=ctx, timeout=10)
    try:
        c.request(method, path, body, headers or {})
        r = c.getresponse()
        return r.status, r.read()
    finally:
        c.close()


def _login(proxy, password=PASSWORD, **headers) -> tuple[int, bytes]:
    body = json.dumps({"mot_de_passe": password})
    return _get(*proxy, "/api/auth/login", "POST", body,
                {"Content-Type": "application/json"} | headers)  # fmt: skip


def test_certificate_trusted_with_the_root_and_api_still_protected(proxy):
    host, port, ctx = proxy
    assert _get(host, port, ctx, "/healthz")[0] == 200
    assert _get(host, port, ctx, "/api/serres")[0] == 401
    with pytest.raises(ssl.SSLError):
        _get(host, port, ssl.create_default_context(), "/healthz")


def test_live_websocket_goes_through(proxy):
    from websockets.sync.client import connect

    host, port, ctx = proxy
    code, body = _login(proxy)
    assert code == 200, body
    token = json.loads(body)["jeton"]
    auth = {"Authorization": f"Bearer {token}"}
    assert _get(host, port, ctx, "/api/serres", headers=auth)[0] == 200
    with connect(f"wss://{host}:{port}/ws/live?jeton={token}", ssl=ctx) as ws:
        ws.ping().wait(5)
    # Last: the client address seen by the API is the one of the connection to Caddy, not the
    # header it sends; five failures block it whatever it claims (docs/18 A2).
    codes = [_login(proxy, "faux", **{"X-Forwarded-For": f"10.0.0.{i}"})[0] for i in range(7)]
    assert 429 in codes
