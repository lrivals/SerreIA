"""Centralised settings of the backend (docs/18 A4): reading, defaults, masked display,
refusal in production without credentials, development unchanged."""

import os
import sys
from argparse import Namespace

import pytest

pytest.importorskip("pydantic_settings")

from backend.agent.config import AgentConfig  # noqa: E402
from backend.agent.couts import taux_usd_eur  # noqa: E402
from backend.db.session import db_url  # noqa: E402
from backend.settings import (  # noqa: E402
    DEFAULT_DB,
    MASK,
    ReglagesInvalides,
    mask_url,
    reglages,
)
from edge.publisher import credentials  # noqa: E402

PROD_OK = {
    "SERREIA_ENV": "prod",
    "SERREIA_DB": "postgresql+psycopg://serre:Fort-42@db:5432/serreia",
    "SERREIA_UI_PASSWORD": "mot-de-passe-ui",
    "SERREIA_UPLOAD_TOKEN": "jeton-du-pi",
    "SERREIA_MQTT_API_PASSWORD": "mqtt-api",
    "SERREIA_MQTT_INGESTION_PASSWORD": "mqtt-ingestion",
}


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    """No `SERREIA_*` of the machine running the tests."""
    for k in list(os.environ):
        if k.startswith("SERREIA_"):
            monkeypatch.delenv(k)


def _set(monkeypatch, env: dict) -> None:
    for k, v in env.items():
        monkeypatch.setenv(k, v)


def test_defaults():
    r = reglages()
    assert r.env == "dev"
    assert r.db == DEFAULT_DB == db_url()
    assert (r.mqtt_host, r.mqtt_port) == ("localhost", 1883)
    assert r.ui_password is None and r.upload_token is None
    assert r.images_quota() == 5 * 1024**3
    assert r.mqtt_credentials("api") is None and r.mqtt_env("api") == {}
    cfg = AgentConfig()
    assert (cfg.modele, cfg.effort, cfg.tokens_jour, cfg.budget_eur_jour) == (
        "claude-sonnet-5-5",
        "medium",
        3_000_000,
        5.0,
    )
    assert taux_usd_eur() == 0.86


def test_reads_the_environment(monkeypatch):
    _set(monkeypatch, {
        "SERREIA_DB": "sqlite:///x.db",
        "SERREIA_UI_PASSWORD": "pw",
        "SERREIA_IMAGES_QUOTA_MO": "10",
        "SERREIA_AGENT_MODEL": "claude-opus-5-5",
        "SERREIA_AGENT_TOKENS_JOUR": "1234",
        "SERREIA_AGENT_CAPTURES_HEURE": "2",
        "SERREIA_USD_EUR": "0.5",
        "SERREIA_MQTT_HOST": "pi.local",
    })  # fmt: skip
    r = reglages()
    assert db_url() == "sqlite:///x.db" and db_url("sqlite://") == "sqlite://"
    assert r.ui_password.get_secret_value() == "pw"
    assert r.images_quota() == 10 * 1024**2
    assert r.mqtt_host == "pi.local"
    cfg = AgentConfig()
    assert (cfg.modele, cfg.tokens_jour, cfg.captures_par_heure) == ("claude-opus-5-5", 1234, 2)
    assert AgentConfig(tokens_jour=7).tokens_jour == 7  # explicit arguments win
    assert taux_usd_eur() == 0.5


def test_parsed_once_per_state_of_the_environment(monkeypatch):
    assert reglages() is reglages()
    monkeypatch.setenv("SERREIA_USD_EUR", "0.9")
    assert reglages().usd_eur == 0.9
    assert reglages() is reglages()


def test_empty_variable_is_unset_and_zero_quota_is_no_limit(monkeypatch):
    _set(monkeypatch, {"SERREIA_UI_PASSWORD": "", "SERREIA_DB": "", "SERREIA_IMAGES_QUOTA_MO": "0"})
    r = reglages()
    assert r.ui_password is None and r.db == DEFAULT_DB
    assert r.images_quota() is None


def test_unreadable_value_names_the_variable(monkeypatch):
    monkeypatch.setenv("SERREIA_AGENT_TOKENS_JOUR", "beaucoup")
    with pytest.raises(ReglagesInvalides, match="SERREIA_AGENT_TOKENS_JOUR"):
        reglages()
    monkeypatch.setenv("SERREIA_AGENT_TOKENS_JOUR", "10")
    monkeypatch.setenv("SERREIA_ENV", "production")
    with pytest.raises(ReglagesInvalides, match="SERREIA_ENV"):
        reglages()


def test_display_masks_the_secrets(monkeypatch):
    _set(monkeypatch, {**PROD_OK, "SERREIA_MQTT_USER": "commun", "SERREIA_MQTT_PASSWORD": "mqtt-c"})
    text = reglages().resume()
    for secret in ("Fort-42", "mot-de-passe-ui", "jeton-du-pi", "mqtt-api", "mqtt-ingestion",
                   "mqtt-c"):  # fmt: skip
        assert secret not in text
    assert f"db=postgresql+psycopg://serre:{MASK}@db:5432/serreia" in text
    assert f"ui_password={MASK}" in text and "mqtt_user=commun" in text
    assert "env=prod" in text
    assert "mot-de-passe-ui" not in repr(reglages())
    # the URL given by --db is the one displayed
    assert f"db=postgresql://a:{MASK}@h/b" in reglages().resume(db="postgresql://a:zz@h/b")


@pytest.mark.parametrize(
    "url, masked",
    [
        ("postgresql+psycopg://u:p@h:5432/d", f"postgresql+psycopg://u:{MASK}@h:5432/d"),
        ("postgresql://u@h/d", "postgresql://u@h/d"),
        ("sqlite:///data/serre.db", "sqlite:///data/serre.db"),
        ("sqlite://", "sqlite://"),
    ],
)
def test_mask_url(url, masked):
    assert mask_url(url) == masked


@pytest.mark.parametrize(
    "env",
    [
        {},
        {"SERREIA_MQTT_USER": "u", "SERREIA_MQTT_PASSWORD": "p"},
        {"SERREIA_MQTT_USER": "u", "SERREIA_MQTT_PASSWORD": "p", "SERREIA_MQTT_API_PASSWORD": "s"},
        {"SERREIA_MQTT_API_PASSWORD": "s", "SERREIA_MQTT_API_USER": "api2"},
        {"SERREIA_MQTT_INGESTION_PASSWORD": "i"},
        {"SERREIA_MQTT_USER": "u"},
    ],
)
def test_mqtt_credentials_as_the_pi_reads_them(monkeypatch, env):
    """Same account as `edge.publisher.credentials` on the same environment, and the
    environment given to `MqttPublisher` leads to it."""
    _set(monkeypatch, env)
    r = reglages()
    for role in ("api", "ingestion"):
        assert r.mqtt_credentials(role) == credentials(role, env)
        assert credentials(role, r.mqtt_env(role)) == credentials(role, env)


def test_mqtt_env_carries_the_ca(monkeypatch):
    monkeypatch.setenv("SERREIA_MQTT_CA", "/etc/serreia/ca.crt")
    assert reglages().mqtt_env("api") == {"SERREIA_MQTT_CA": "/etc/serreia/ca.crt"}


def test_dev_accepts_missing_credentials():
    r = reglages()
    assert r.problemes(mqtt_role="api", ui=True) == []
    r.verifier(mqtt_role="api", ui=True)


def test_prod_refuses_missing_credentials(monkeypatch):
    monkeypatch.setenv("SERREIA_ENV", "prod")
    r = reglages()
    problems = r.problemes(mqtt_role="api", ui=True)
    assert len(problems) == 3
    with pytest.raises(ReglagesInvalides) as e:
        r.verifier(mqtt_role="api", ui=True)
    msg = str(e.value)
    assert "démarrage refusé" in msg
    assert "SERREIA_UI_PASSWORD" in msg and "SERREIA_DB" in msg
    assert "SERREIA_MQTT_API_PASSWORD" in msg
    assert "serreia:serreia" not in msg  # the known password is not repeated


def test_prod_refuses_the_compose_password_elsewhere(monkeypatch):
    _set(monkeypatch, {**PROD_OK, "SERREIA_DB": "postgresql+psycopg://serreia:serreia@db/serre"})
    assert [p for p in reglages().problemes() if "SERREIA_DB" in p]
    # --db wins over SERREIA_DB, in the check too
    assert reglages().problemes(db="sqlite:///data/serre.db") == []


def test_prod_refuses_a_user_without_password(monkeypatch):
    _set(monkeypatch, {**PROD_OK, "SERREIA_MQTT_INGESTION_PASSWORD": "",
                       "SERREIA_MQTT_USER": "commun"})  # fmt: skip
    assert len(reglages().problemes(mqtt_role="ingestion")) == 1


def test_prod_accepts_complete_settings(monkeypatch):
    _set(monkeypatch, PROD_OK)
    r = reglages()
    for role in ("api", "ingestion", None):
        r.verifier(mqtt_role=role, ui=True)


def test_prod_api_does_not_start_without_credentials(monkeypatch, capsys):
    from backend.api import __main__ as api

    monkeypatch.setenv("SERREIA_ENV", "prod")
    monkeypatch.setattr(sys, "argv", ["backend.api", "--mqtt", "none", "--agent", "none"])
    monkeypatch.setattr(api, "make_engine", lambda *a: pytest.fail("démarré sans réglages"))
    with pytest.raises(SystemExit) as e:
        api.main()
    assert "SERREIA_UI_PASSWORD" in str(e.value.code)


def test_prod_ingestion_does_not_start_without_mqtt_account(monkeypatch):
    from backend.ingestion import __main__ as ingestion

    _set(monkeypatch, {**PROD_OK, "SERREIA_MQTT_INGESTION_PASSWORD": ""})
    monkeypatch.setattr(sys, "argv", ["backend.ingestion"])
    monkeypatch.setattr(ingestion, "make_engine", lambda *a: pytest.fail("démarré"))
    with pytest.raises(SystemExit) as e:
        ingestion.main()
    assert "SERREIA_MQTT_INGESTION_PASSWORD" in str(e.value.code)


def test_api_settings_from_the_environment_and_the_command_line(monkeypatch, tmp_path):
    from backend.api.__main__ import settings_of

    _set(monkeypatch, {**PROD_OK, "SERREIA_IMAGES_QUOTA_MO": "0"})
    args = Namespace(images=tmp_path, install=None, rsync="pi:/etc/serreia/serre.yaml")
    s = settings_of(reglages(), args)
    assert (s.password, s.upload_token) == ("mot-de-passe-ui", "jeton-du-pi")
    assert s.images == tmp_path and s.images_quota is None
    assert s.config_rsync == "pi:/etc/serreia/serre.yaml"
