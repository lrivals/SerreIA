"""Logs of the services (docs/18 A5, `common/journaux.py`): text by default, one JSON object
per line with `SERREIA_LOG_FORMAT=json`, `request_id` of the HTTP request of the API."""

import io
import json
import logging
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from common import journaux
from common.journaux import REQUEST_ID, FormatJson

ROOT = Path(__file__).resolve().parents[1]


def line(record_or_logger, fmt=None) -> dict:
    return json.loads((fmt or FormatJson()).format(record_or_logger))


def record(msg="message", *args, level=logging.INFO, exc_info=None) -> logging.LogRecord:
    return logging.LogRecord("serreia.test", level, __file__, 1, msg, args, exc_info)


def test_json_line_fields():
    d = line(record("zone %s : %d °C", "z1", 21))
    assert set(d) == {"ts", "niveau", "logger", "message"}
    assert d["niveau"] == "INFO" and d["logger"] == "serreia.test"
    assert d["message"] == "zone z1 : 21 °C"  # accents kept, arguments applied
    assert d["ts"].endswith("+00:00") and "T" in d["ts"]


def test_json_line_with_exception_is_one_line():
    try:
        raise ValueError("boum\nsur deux lignes")
    except ValueError:
        r = record("échec", level=logging.ERROR, exc_info=sys.exc_info())
    text = FormatJson().format(r)
    assert "\n" not in text
    d = json.loads(text)
    assert d["niveau"] == "ERROR" and "ValueError: boum" in d["exception"]
    assert "Traceback" in d["exception"]


def test_request_id_from_the_context():
    token = REQUEST_ID.set("abc-123")
    try:
        assert line(record())["request_id"] == "abc-123"
    finally:
        REQUEST_ID.reset(token)
    assert "request_id" not in line(record())


@pytest.mark.parametrize(
    ("valeur", "attendu"),
    [(None, "texte"), ("", "texte"), ("json", "json"), (" JSON ", "json"), ("texte", "texte")],
)
def test_format_of(monkeypatch, valeur, attendu):
    monkeypatch.delenv(journaux.ENV, raising=False)
    assert journaux.format_of(valeur) == attendu
    if valeur is not None:
        monkeypatch.setenv(journaux.ENV, valeur)
        assert journaux.format_of() == attendu


@contextmanager
def bare_root():
    """The root logger without handler (pytest installs its own while a test runs),
    restored afterwards."""
    log = logging.getLogger()
    saved = log.handlers[:], log.level
    log.handlers.clear()
    try:
        yield
    finally:
        for h in log.handlers:
            h.close()
        log.handlers[:] = saved[0]
        log.setLevel(saved[1])


@contextmanager
def configured(**kw):
    """`journaux.configurer(**kw)` on a bare root logger, its stream captured."""
    with bare_root():
        fmt = journaux.configurer(**kw)
        (handler,) = logging.getLogger().handlers
        handler.setStream(out := io.StringIO())
        yield fmt, out


def test_configurer_json_from_the_environment(monkeypatch):
    monkeypatch.setenv(journaux.ENV, "json")
    with configured() as (fmt, out):
        logging.getLogger("edge.controller").info("cycle %d", 3)
        logging.getLogger("x").debug("pas affiché")
    assert fmt == "json"
    (text,) = out.getvalue().splitlines()
    assert json.loads(text)["message"] == "cycle 3"


def test_configurer_text_by_default_unchanged(monkeypatch):
    monkeypatch.delenv(journaux.ENV, raising=False)
    with configured() as (fmt, out):
        logging.getLogger("edge.controller").warning("cycle %d", 3)
    assert fmt == "texte"
    assert out.getvalue().rstrip().endswith(" WARNING edge.controller cycle 3")
    with pytest.raises(json.JSONDecodeError):
        json.loads(out.getvalue())


def test_configurer_argument_wins(monkeypatch):
    monkeypatch.setenv(journaux.ENV, "json")
    with configured(format="texte", texte="%(levelname)s %(message)s") as (fmt, out):
        logging.getLogger("a").info("x")
    assert fmt == "texte" and out.getvalue() == "INFO x\n"


def test_configurer_unknown_format_falls_back_to_text(monkeypatch):
    monkeypatch.setenv(journaux.ENV, "xml")
    with bare_root():
        assert journaux.configurer() == "texte"
        (handler,) = logging.getLogger().handlers
        assert not isinstance(handler.formatter, FormatJson)


def test_configurer_keeps_existing_handlers():
    with bare_root():
        existing = logging.StreamHandler(io.StringIO())
        logging.getLogger().addHandler(existing)
        journaux.configurer(format="json")
        assert logging.getLogger().handlers == [existing]  # like basicConfig


def test_service_logs_json_in_a_subprocess(tmp_path):
    """What a service started by systemd writes on stderr, one JSON object per line."""
    code = (
        "import logging\n"
        "from common import journaux\n"
        "journaux.configurer()\n"
        "logging.getLogger('edge.controller.service').info('démarré')\n"
        "try:\n    1 / 0\nexcept ZeroDivisionError:\n"
        "    logging.getLogger('edge').exception('cycle en échec')\n"
    )
    env = {"SERREIA_LOG_FORMAT": "json", "PATH": "/usr/bin:/bin"}
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True,
                       text=True, timeout=30, check=True)  # fmt: skip
    lines = [json.loads(x) for x in r.stderr.splitlines()]
    assert [x["message"] for x in lines] == ["démarré", "cycle en échec"]
    assert "ZeroDivisionError" in lines[1]["exception"]


# --- request_id of the API --------------------------------------------------------------


def test_request_id_of_the_api_in_the_logs():
    """The `RequestMetrics` middleware puts the X-Request-ID in the context of the request:
    async and sync (thread pool) routes log it; nothing outside a request."""
    from backend.api.sante import HttpStats, RequestMetrics

    app = FastAPI()
    log = logging.getLogger("serreia.test.api")

    @app.get("/async")
    async def route_async():
        log.info("async")
        return {}

    @app.get("/sync")
    def route_sync():
        log.info("sync")
        return {}

    app.add_middleware(RequestMetrics, stats=HttpStats())
    out = io.StringIO()
    handler = logging.StreamHandler(out)
    handler.setFormatter(FormatJson())
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    try:
        client = TestClient(app)
        r = client.get("/async", headers={"X-Request-ID": "req-du-front-1"})
        assert r.headers["X-Request-ID"] == "req-du-front-1"
        r = client.get("/sync")
        generated = r.headers["X-Request-ID"]
        log.info("hors requête")
    finally:
        log.removeHandler(handler)
    lines = [json.loads(x) for x in out.getvalue().splitlines()]
    assert [(x["message"], x.get("request_id")) for x in lines] == [
        ("async", "req-du-front-1"),
        ("sync", generated),
        ("hors requête", None),
    ]
    assert REQUEST_ID.get() is None


def test_backend_setting_and_uvicorn_options(monkeypatch):
    pytest.importorskip("pydantic_settings")
    from backend.api.__main__ import http_options
    from backend.settings import ReglagesInvalides, reglages

    for k in [k for k in __import__("os").environ if k.startswith("SERREIA_")]:
        monkeypatch.delenv(k)
    assert reglages().log_format == "texte"
    assert "log_config" not in http_options(reglages())  # uvicorn keeps its own logging
    monkeypatch.setenv("SERREIA_LOG_FORMAT", "json")
    assert reglages().log_format == "json"
    assert http_options(reglages())["log_config"] is None  # through the JSON root logger
    monkeypatch.setenv("SERREIA_LOG_FORMAT", "xml")
    with pytest.raises(ReglagesInvalides, match="SERREIA_LOG_FORMAT"):
        reglages()


def test_edge_does_not_need_the_backend():
    """`common/journaux.py` imports neither `backend` nor a third-party package."""
    code = (
        "import sys\nimport common.journaux\n"
        "assert not [m for m in sys.modules if m.split('.')[0] in "
        "('backend', 'fastapi', 'pydantic', 'sqlalchemy')], sorted(sys.modules)\n"
    )
    subprocess.run([sys.executable, "-c", code], cwd=ROOT, check=True, timeout=30)
