"""Optional authentication of the UI and of the Pi (docs/12 §1, docs/18 A2).

Without `password` (no `SERREIA_UI_PASSWORD`), the API is open on the LAN: development, the
simulator. With it, every route of `/api` needs `Authorization: Bearer <token>`, the reads
too, and so does `WS /ws/live`. A browser sets no header on a WebSocket nor on an `<img>`:
the WS and `GET /api/images/{id}` take the token in `?jeton=`. Open: `GET /api/auth` (the UI
asks whether to log in), the login and the logout.

The session tokens are signed (HMAC-SHA256 of the user and the expiry), with a key derived
from a secret kept on disk (`secret`, generated at the first start, mode 600) and from the
password: they survive a restart of the API, expire after `TOKEN_TTL`, and changing the
password logs everyone out. The logout revokes the token until its expiry; with a secret on
disk, the revocations are kept next to it (`ui_revoques.json`, mode 600, SHA-256 of the
tokens only, expired ones purged) so that a restart does not bring a logged out token back.

`POST /api/images` (the camera_service uploader of the Pi) takes its own token,
`SERREIA_UPLOAD_TOKEN`, when it is set; otherwise it follows the rule of the other writes.
The login is limited to `LOGIN_MAX` failures per minute and per IP (429 beyond), and every
failure is logged.
"""

import base64
import hashlib
import hmac
import json
import logging
import math
import os
import secrets
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .deps import Now, User, bearer, user
from .reponses import Route
from .reponses import auth as rep

log = logging.getLogger(__name__)

TOKEN_TTL = timedelta(days=7)
LOGIN_MAX, LOGIN_WINDOW_S = 5, 60.0  # failures per IP in the sliding window
UPLOAD = "/api/images"
REVOKED_FILE = "ui_revoques.json"  # next to the signing secret
# Open without a token: whether the authentication is required, the login, the logout.
OPEN = ("/api/auth", "/api/auth/login", "/api/auth/logout")

router = APIRouter(prefix="/auth", tags=["auth"], route_class=Route)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _read_revocations(path: Path | None) -> dict[str, int]:
    if path is None:
        return {}
    try:
        data = json.loads(path.read_text())
        return {str(d): int(exp) for d, exp in data.items()}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, TypeError, AttributeError) as e:
        log.error("révocations illisibles (%s) : %s, ignorées", path, e)
        return {}


def _write_revocations(path: Path, revoked: dict[str, int]) -> None:
    """Atomic (temporary file then os.replace), mode 600. A failure is logged: the revocation
    still holds in memory until the next restart."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(revoked, f)
        os.replace(tmp, path)
    except OSError as e:
        log.error("révocations non enregistrées (%s) : %s", path, e)
        tmp.unlink(missing_ok=True)


def load_secret(path: Path) -> bytes:
    """The signing secret of `path`, created (32 random bytes, mode 600) when missing."""
    try:
        return bytes.fromhex(path.read_text().strip())
    except FileNotFoundError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    key = secrets.token_bytes(32)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:  # another process created it meanwhile
        return bytes.fromhex(path.read_text().strip())
    with os.fdopen(fd, "w") as f:
        f.write(key.hex())
    log.info("secret de signature des sessions créé : %s", path)
    return key


@dataclass
class Auth:
    password: str | None = None
    secret: Path | None = None  # signing secret on disk; None: random, lost at restart
    upload_token: str | None = None  # SERREIA_UPLOAD_TOKEN of the Pi
    monotonic: Callable[[], float] = time.monotonic  # clock of the login rate limit
    _revoked: dict[str, int] | None = field(default=None, repr=False)  # SHA-256 → expiry (s)
    failures: dict[str, deque] = field(default_factory=dict)  # IP → times of the failures
    _key: bytes | None = field(default=None, repr=False)

    @property
    def required(self) -> bool:
        return bool(self.password)

    @property
    def key(self) -> bytes:
        if self._key is None:
            base = load_secret(self.secret) if self.secret else secrets.token_bytes(32)
            pw = (self.password or "").encode()
            self._key = hmac.new(base, b"serreia-session\0" + pw, hashlib.sha256).digest()
        return self._key

    def _sign(self, payload: bytes) -> str:
        return _b64(hmac.new(self.key, payload, hashlib.sha256).digest())

    def issue(self, user: str, expiry: datetime) -> str:
        payload = json.dumps({"u": user, "exp": int(expiry.timestamp())}).encode()
        return f"{_b64(payload)}.{self._sign(payload)}"

    def _verify(self, token: str) -> tuple[str, datetime] | None:
        body, _, sig = token.partition(".")
        try:
            payload = _unb64(body)
            if not hmac.compare_digest(sig, self._sign(payload)):
                return None
            data = json.loads(payload)
            return str(data["u"]), datetime.fromtimestamp(int(data["exp"]), UTC)
        except (ValueError, KeyError, TypeError):  # binascii.Error is a ValueError
            return None

    def login(self, password: str, user: str, now: datetime, ip: str) -> str:
        self._throttle(ip)
        if not self.required or not hmac.compare_digest(password.encode(), self.password.encode()):
            self.failures.setdefault(ip, deque()).append(self.monotonic())
            log.warning("échec de connexion de %s (utilisateur %r)", ip, user)
            raise HTTPException(401, "mot de passe incorrect")
        return self.issue(user, now + TOKEN_TTL)

    def _throttle(self, ip: str) -> None:
        t = self.monotonic()
        for k in list(self.failures) if len(self.failures) > 1024 else [ip]:
            q = self.failures.get(k)
            while q and q[0] <= t - LOGIN_WINDOW_S:
                q.popleft()
            if q is not None and not q:
                del self.failures[k]
        q = self.failures.get(ip)
        if q and len(q) >= LOGIN_MAX:
            wait = max(1, math.ceil(q[0] + LOGIN_WINDOW_S - t))
            log.warning("connexion refusée à %s : %d échecs en %d s", ip, len(q), LOGIN_WINDOW_S)
            raise HTTPException(429, f"trop d'essais : réessayer dans {wait} s",
                                headers={"Retry-After": str(wait)})  # fmt: skip

    def user(self, token: str | None, now: datetime) -> str | None:
        if not token or _digest(token) in self.revoked:
            return None
        entry = self._verify(token)
        if entry is None or entry[1] <= now:
            return None
        return entry[0]

    @property
    def revocations_path(self) -> Path | None:
        return self.secret.with_name(REVOKED_FILE) if self.secret else None

    @property
    def revoked(self) -> dict[str, int]:
        """SHA-256 of the revoked tokens → their expiry (epoch s), read once from disk."""
        if self._revoked is None:
            self._revoked = _read_revocations(self.revocations_path)
        return self._revoked

    def revoke(self, token: str, now: datetime) -> None:
        entry = self._verify(token)
        if entry is None or entry[1] <= now:
            return
        t = now.timestamp()
        kept = {d: exp for d, exp in self.revoked.items() if exp > t}  # purge
        kept[_digest(token)] = int(entry[1].timestamp())
        self._revoked = kept
        if self.revocations_path:
            _write_revocations(self.revocations_path, kept)

    def upload_ok(self, token: str | None) -> bool:
        return bool(token) and hmac.compare_digest(token.encode(), self.upload_token.encode())


def _denied() -> HTTPException:
    return HTTPException(401, "authentification requise", headers={"WWW-Authenticate": "Bearer"})


def check(request: Request) -> None:
    """Dependency of the /api router: with a password, every route needs a valid session
    token; the upload of the Pi needs its own token when one is set."""
    auth: Auth = request.app.state.auth
    path = request.url.path
    if auth.upload_token and request.method == "POST" and path == UPLOAD:
        if not auth.upload_ok(bearer(request)):
            raise _denied()
        return
    if not auth.required or request.method == "OPTIONS" or path in OPEN:
        return
    if user(request) is None:
        raise _denied()


class Login(BaseModel):
    mot_de_passe: str = Field(min_length=1)
    utilisateur: str = Field(default="ui", min_length=1, max_length=64)


@router.get("", response_model=rep.StatutAuth)
def status(request: Request, u: User) -> dict:
    return dict(requise=request.app.state.auth.required, utilisateur=u)


@router.post("/login", response_model=rep.Jeton)
def login(body: Login, request: Request, now: Now) -> dict:
    ip = request.client.host if request.client else "?"
    token = request.app.state.auth.login(body.mot_de_passe, body.utilisateur, now, ip)
    return dict(jeton=token, utilisateur=body.utilisateur, expire=now + TOKEN_TTL)


@router.post("/logout", response_model=rep.Ok)
def logout(request: Request, now: Now) -> dict:
    token = bearer(request)
    if token:
        request.app.state.auth.revoke(token, now)
    return dict(ok=True)
