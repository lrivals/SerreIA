"""Settings of the backend, read from the environment in one place (docs/18 A4).

Every `SERREIA_*` variable the backend uses is a field of `Reglages` (name = `SERREIA_` +
field, case-insensitive; an empty variable counts as unset):

- `SERREIA_ENV`: `dev` (default) or `prod`. In `prod`, `verifier` refuses to start without
  the UI password, with the database of `backend/docker-compose.yml` and its known
  password, or without the MQTT account of the service;
- `SERREIA_DB`: SQLAlchemy URL, the PostgreSQL + TimescaleDB of the compose by default;
- `SERREIA_MQTT_HOST` / `SERREIA_MQTT_PORT`: broker (localhost:1883), `--host` / `--port`
  win; `SERREIA_MQTT_USER` / `SERREIA_MQTT_PASSWORD`, `SERREIA_MQTT_API_*` and
  `SERREIA_MQTT_INGESTION_*` (`_USER`, `_PASSWORD`): accounts on the broker (docs/18 M2,
  same rules as `edge.publisher.credentials`), `SERREIA_MQTT_CA`: CA for TLS;
- `SERREIA_UI_PASSWORD`, `SERREIA_UPLOAD_TOKEN`, `SERREIA_IMAGES_QUOTA_MO` (5 Go when
  unset, 0: no limit), `SERREIA_IMAGES`, `SERREIA_UI_SECRET`: API (docs/12, docs/18 A2);
- `SERREIA_PUSH` (on by default, `0` turns it off) and `SERREIA_PUSH_SUJET` (`mailto:` or
  `https:` contact of the VAPID token): Web Push notifications of the critical alerts
  (`backend.push`, docs/18 U6), keys in `push_vapid.pem` next to `SERREIA_UI_SECRET`;
- `SERREIA_AGENT_*`, `SERREIA_USD_EUR`: agent (`backend.agent.config`, `couts`);
- `SERREIA_LOG_FORMAT`: `texte` (default) or `json`, one object per line (`common.journaux`,
  docs/18 A5). The Pi reads the same variable through `common.journaux`.

`reglages()` parses the environment once and gives back the same object while the
`SERREIA_*` variables do not change (a changed variable, in a test, is read again).
`resume()` is what the services log at startup: secrets masked, password of the database
URL too. The Pi (`edge/`) does not import this module: it keeps reading its environment.
"""

import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from common.paths import resolve

DEFAULT_DB = "postgresql+psycopg://serreia:serreia@localhost:5432/serreia"
COMPOSE_DB_PASSWORD = "serreia"  # POSTGRES_PASSWORD of backend/docker-compose.yml
MASK = "***"
ROLES = ("api", "ingestion")  # backend accounts on the broker (backend/mosquitto/acl)
PUSH_CLE = "push_vapid.pem"  # VAPID keys of the notifications, next to the UI secret
PUSH_SUJET = "mailto:serreia@localhost"  # contact of the VAPID token (RFC 8292 §2.1)


class ReglagesInvalides(ValueError):
    """Settings that forbid the start (unreadable value, or production without secrets)."""


class Reglages(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SERREIA_", env_ignore_empty=True, frozen=True, extra="ignore"
    )

    env: Literal["dev", "prod"] = "dev"
    db: str = DEFAULT_DB

    mqtt_host: str = "localhost"
    mqtt_port: int = 1883
    mqtt_user: str | None = None
    mqtt_password: SecretStr | None = None
    mqtt_api_user: str | None = None
    mqtt_api_password: SecretStr | None = None
    mqtt_ingestion_user: str | None = None
    mqtt_ingestion_password: SecretStr | None = None
    mqtt_ca: Path | None = None

    ui_password: SecretStr | None = None
    upload_token: SecretStr | None = None
    images_quota_mo: int | None = None  # None: 5 Go (backend.api.app.Settings), 0: no limit
    images: Path = resolve("data/images")
    ui_secret: Path = resolve("data/ui_secret.key")
    # Reverse proxies whose X-Forwarded-For gives the client IP (uvicorn
    # forwarded_allow_ips: IPs or networks, comma separated): login rate limit and the
    # local access to /metrics then see the real client (docs/18 A2).
    proxies: str = "127.0.0.1"
    # Web Push notifications of the critical alerts (backend.push, docs/18 U6).
    push: bool = True
    push_sujet: str = PUSH_SUJET

    agent_model: str = "claude-sonnet-5-5"
    agent_effort: str = "medium"
    agent_tokens_conversation: int = 400_000
    agent_tokens_jour: int = 3_000_000
    agent_budget_eur_jour: float = 5.0
    agent_captures_heure: int = 6
    agent_compaction_tokens: int = 150_000
    agent_compaction_tours: int = 2
    usd_eur: float = 0.86  # 1 USD in EUR, to update by hand (backend.agent.couts)

    log_format: Literal["texte", "json"] = "texte"  # common/journaux.py (docs/18 A5)

    # --- MQTT -----------------------------------------------------------------------------

    def mqtt_credentials(self, role: str | None = None) -> tuple[str, str | None] | None:
        """(user, password) of a backend service on the broker, as
        `edge.publisher.credentials` reads them: the account of the role, else the common
        one, else None (anonymous)."""
        if role:
            key = re.sub(r"[^a-z0-9]", "_", role.lower())
            password = getattr(self, f"mqtt_{key}_password", None)
            if password is not None:
                return getattr(self, f"mqtt_{key}_user", None) or role, password.get_secret_value()
        if self.mqtt_user:
            return self.mqtt_user, secret_value(self.mqtt_password)
        return None

    def mqtt_env(self, role: str | None = None) -> dict[str, str]:
        """Environment for `edge.publisher.configure` (`MqttPublisher(env=…)`): the account
        of `role` and the CA, so that the Pi side keeps no dependency on the backend."""
        env = {}
        if (creds := self.mqtt_credentials(role)) is not None:
            env["SERREIA_MQTT_USER"] = creds[0]
            if creds[1]:
                env["SERREIA_MQTT_PASSWORD"] = creds[1]
        if self.mqtt_ca is not None:
            env["SERREIA_MQTT_CA"] = str(self.mqtt_ca)
        return env

    # --- API ------------------------------------------------------------------------------

    def images_quota(self) -> int | None:
        """Quota of the captures in bytes; None: no limit; 5 Go when unset."""
        if self.images_quota_mo is None:
            return 5 * 1024**3
        return self.images_quota_mo * 1024**2 or None

    @field_validator("push_sujet")
    @classmethod
    def _sujet(cls, v: str) -> str:
        if not re.match(r"^(mailto:[^@\s]+@[^@\s]+|https://\S+)$", v):
            raise ValueError("mailto:adresse ou https://… attendu")
        return v

    def push_cle(self) -> Path:
        """VAPID keys of the notifications: next to the signing secret of the UI."""
        return self.ui_secret.with_name(PUSH_CLE)

    # --- checks and display ---------------------------------------------------------------

    def problemes(
        self, db: str | None = None, mqtt_role: str | None = None, ui: bool = False
    ) -> list[str]:
        """What forbids a start in production (empty in `dev`). `db`: effective URL (`--db`),
        `mqtt_role`: account needed on the broker (None: no broker), `ui`: the API."""
        if self.env != "prod":
            return []
        out = []
        if ui and self.ui_password is None:
            out.append("SERREIA_UI_PASSWORD absent : l'interface serait ouverte à tout le réseau")
        url = db or self.db
        if url == DEFAULT_DB or _password_of(url) == COMPOSE_DB_PASSWORD:
            out.append(
                "SERREIA_DB : base par défaut du compose ou son mot de passe connu "
                f"({mask_url(url)}), à remplacer par un compte dédié"
            )
        if mqtt_role is not None:
            creds = self.mqtt_credentials(mqtt_role)
            if creds is None or not creds[1]:
                var = "SERREIA_MQTT_" + re.sub(r"[^A-Z0-9]", "_", mqtt_role.upper())
                out.append(
                    f"identifiants MQTT absents pour « {mqtt_role} » : {var}_PASSWORD "
                    "ou SERREIA_MQTT_USER / SERREIA_MQTT_PASSWORD (python -m tools.mqtt_passwords)"
                )
        return out

    def verifier(self, db: str | None = None, mqtt_role: str | None = None, ui: bool = False):
        """Raise `ReglagesInvalides` (message in French, one line per problem) when
        `problemes` is not empty."""
        if out := self.problemes(db, mqtt_role, ui):
            raise ReglagesInvalides(
                "SERREIA_ENV=prod : démarrage refusé\n" + "\n".join(f"- {p}" for p in out)
            )

    def resume(self, db: str | None = None) -> str:
        """Effective settings on one line, secrets masked (`db`: URL given by `--db`)."""
        values = self.model_dump()
        values["db"] = mask_url(db or self.db)
        parts = []
        for name, value in values.items():
            if isinstance(value, SecretStr):
                value = MASK
            elif value is None:
                value = "-"
            parts.append(f"{name}={value}")
        return ", ".join(parts)


def secret_value(value: SecretStr | None) -> str | None:
    return value.get_secret_value() if value is not None else None


def _password_of(url: str) -> str | None:
    try:
        return urlsplit(url).password
    except ValueError:
        return None


def mask_url(url: str) -> str:
    """URL with its password replaced by `***` (`postgresql://u:***@host/db`)."""
    return re.sub(r"(://[^/:@]*:)[^@/]*@", rf"\1{MASK}@", url)


@lru_cache(maxsize=4)
def _parse(snapshot: tuple[tuple[str, str], ...]) -> Reglages:
    try:
        return Reglages()
    except ValidationError as e:
        lines = [
            f"- SERREIA_{'_'.join(map(str, err['loc'])).upper()} : valeur refusée ({err['msg']})"
            for err in e.errors()
        ]
        raise ReglagesInvalides("réglages illisibles\n" + "\n".join(lines)) from None


def reglages() -> Reglages:
    """The settings of the process, parsed once per state of the `SERREIA_*` variables."""
    snapshot = tuple(sorted((k, v) for k, v in os.environ.items() if k.startswith("SERREIA_")))
    return _parse(snapshot)
