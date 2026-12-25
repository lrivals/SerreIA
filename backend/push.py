"""Web Push notifications of the critical alerts (docs/18 U6, docs/12 §1).

The browser of a phone subscribes (`PushManager.subscribe`, `POST /api/push/abonnements`):
the server keeps its endpoint and its keys (table `push_abonnement`). When the ingestion
writes a new `critique` alert, the `Pousseur` sends it to every subscription, from a thread
of its own: a slow or unreachable push service never holds the writing nor the MQTT callback.

- VAPID keys (RFC 8292): P-256, private key in PEM next to the signing secret of the UI
  (`data/push_vapid.pem`), created at the first use (mode 600, written then linked: two
  processes starting together keep the same key). The API gives the public key to the
  browser, the ingestion signs with the private one;
- message encrypted for the browser (RFC 8291, `aes128gcm` of RFC 8188, one record), short
  JSON: title, zone, message, page of the alerts, tag = id of the alert;
- `TTL` 12 h, `Urgency: high`. A 404 or 410 of the push service: subscription gone,
  deleted. Any other failure: counted (`echecs`, consecutive), the subscription kept.

`SERREIA_PUSH=0` turns it off; `SERREIA_PUSH_SUJET` (`mailto:` or `https:`) is the contact
given to the push services in the VAPID token.
"""

import hashlib
import hmac
import json
import logging
import os
import queue
import struct
import threading
import time
import urllib.error
import urllib.request
from base64 import urlsafe_b64decode, urlsafe_b64encode
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import select

from .db import models as m
from .settings import PUSH_SUJET

log = logging.getLogger(__name__)

SUJET = PUSH_SUJET  # SERREIA_PUSH_SUJET; some push services want a real address
NIVEAU = "critique"  # the only level sent
TTL_S = 12 * 3600  # kept by the push service while the phone is off
JWT_S = 12 * 3600  # validity of the VAPID token (24 h at most, RFC 8292 §2)
DELAI_S = 10.0  # HTTP timeout of one sending
FILE_MAX = 100  # alerts waiting to be sent; beyond, dropped (logged)
RS = 4096  # record size of aes128gcm
MESSAGE_MAX = 300  # characters of the alert in the notification
PAGE = "/tableau"  # dashboard of the zone, its active alerts

# endpoint, encrypted body, headers → HTTP status of the push service
Envoi = Callable[[str, bytes, dict[str, str]], int]


def b64u(data: bytes) -> str:
    return urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64u(text: str) -> bytes:
    return urlsafe_b64decode(text + "=" * (-len(text) % 4))


# --- VAPID keys -----------------------------------------------------------------------------


def charger_cle(path: Path) -> ec.EllipticCurvePrivateKey:
    """The VAPID private key of `path`, created (P-256, PEM, mode 600) when missing. Written
    to a temporary file then linked: never half written, and a key created meanwhile by
    another process wins."""
    try:
        return _lire_cle(path)
    except FileNotFoundError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(pem)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.link(tmp, path)
        except FileExistsError:
            return _lire_cle(path)
    finally:
        tmp.unlink(missing_ok=True)
    log.info("clés VAPID des notifications créées : %s", path)
    return key


def _lire_cle(path: Path) -> ec.EllipticCurvePrivateKey:
    key = serialization.load_pem_private_key(path.read_bytes(), password=None)
    if not isinstance(key, ec.EllipticCurvePrivateKey) or key.curve.name != "secp256r1":
        raise ValueError(f"{path} : pas une clé P-256")
    return key


def point(key: ec.EllipticCurvePublicKey) -> bytes:
    """Uncompressed point (65 bytes) of a public key: `applicationServerKey`, `p256dh`."""
    return key.public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )


def jeton_vapid(
    key: ec.EllipticCurvePrivateKey, endpoint: str, sujet: str, maintenant: float | None = None
) -> str:
    """Signed JWT (ES256) of RFC 8292: audience = origin of the push service."""
    u = urlsplit(endpoint)
    now = int(time.time() if maintenant is None else maintenant)
    entete = {"typ": "JWT", "alg": "ES256"}
    claims = {"aud": f"{u.scheme}://{u.netloc}", "exp": now + JWT_S, "sub": sujet}
    corps = ".".join(b64u(json.dumps(x, separators=(",", ":")).encode()) for x in (entete, claims))
    r, s = decode_dss_signature(key.sign(corps.encode(), ec.ECDSA(hashes.SHA256())))
    return f"{corps}.{b64u(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"


# --- encryption (RFC 8291) ------------------------------------------------------------------


def _hmac(key: bytes, data: bytes) -> bytes:
    return hmac.new(key, data, hashlib.sha256).digest()


def chiffrer(
    message: bytes,
    p256dh: bytes,
    auth: bytes,
    ephemere: ec.EllipticCurvePrivateKey | None = None,
    sel: bytes | None = None,
) -> bytes:
    """`message` encrypted for the browser of `p256dh` (its public key) and `auth` (its
    secret): `aes128gcm` body with its header (salt, record size, key of the server), one
    record. `ephemere` and `sel` are drawn at random; given, by the test vector only."""
    ua = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), p256dh)
    ephemere = ephemere or ec.generate_private_key(ec.SECP256R1())
    sel = sel or os.urandom(16)
    serveur = point(ephemere.public_key())
    secret = ephemere.exchange(ec.ECDH(), ua)
    # HKDF (RFC 5869) with SHA-256; each output is shorter than one hash: one round.
    prk_cle = _hmac(auth, secret)
    ikm = _hmac(prk_cle, b"WebPush: info\x00" + p256dh + serveur + b"\x01")
    prk = _hmac(sel, ikm)
    cek = _hmac(prk, b"Content-Encoding: aes128gcm\x00\x01")[:16]
    nonce = _hmac(prk, b"Content-Encoding: nonce\x00\x01")[:12]
    enregistrement = message + b"\x02"  # delimiter of the last record, no padding
    if len(enregistrement) + 16 > RS:
        raise ValueError(f"message trop long ({len(message)} octets)")
    chiffre = AESGCM(cek).encrypt(nonce, enregistrement, None)
    return sel + struct.pack("!IB", RS, len(serveur)) + serveur + chiffre


# --- HTTP -----------------------------------------------------------------------------------


class _SansRedirection(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # a redirection is a failure
        return None


_OUVREUR = urllib.request.build_opener(_SansRedirection)


def envoyer_http(endpoint: str, corps: bytes, entetes: dict[str, str]) -> int:
    """POST to the push service; its HTTP status. A network error raises."""
    req = urllib.request.Request(endpoint, data=corps, headers=entetes, method="POST")
    try:
        with _OUVREUR.open(req, timeout=DELAI_S) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


# --- sending --------------------------------------------------------------------------------


def contenu(alerte: dict) -> dict:
    """JSON of the notification of an alert (row of `alerte`)."""
    zone, texte = alerte["zone"], str(alerte["message"])
    if len(texte) > MESSAGE_MAX:
        texte = texte[: MESSAGE_MAX - 1] + "…"
    ts = alerte.get("ts")
    return dict(
        titre=f"Alerte critique, zone {zone}",
        corps=texte,
        zone=zone,
        url=f"{PAGE}?zone={zone}",
        tag=str(alerte["id"]),
        ts=ts.isoformat() if isinstance(ts, datetime) else ts,
    )


@dataclass(frozen=True)
class Resultat:
    statut: int | None  # HTTP status; None: network error
    erreur: str | None = None
    supprime: bool = False  # 404 / 410: subscription deleted

    @property
    def ok(self) -> bool:
        return self.statut is not None and 200 <= self.statut < 300


class Pousseur:
    """Sends the critical alerts to the subscriptions of `push_abonnement`.

    `alertes(rows)`, called by the ingestion with the alerts it has just written for the first
    time, only puts the critical ones in a bounded queue; the thread of `start()` sends them.
    Without the thread (tests), `vider()` sends what waits. `envoi` does the HTTP request (a
    fake in the tests)."""

    def __init__(
        self,
        sessions,
        cle: Path,
        sujet: str = SUJET,
        envoi: Envoi = envoyer_http,
        file_max: int = FILE_MAX,
        clock: Callable[[], datetime] | None = None,
    ):
        self.sessions, self.chemin_cle, self.sujet, self.envoi = sessions, cle, sujet, envoi
        self.clock = clock or (lambda: datetime.now(UTC))
        self.file: queue.Queue[dict | None] = queue.Queue(maxsize=file_max)
        self.envoyes = self.echecs = self.supprimes = self.abandonnes = 0
        self._cle: ec.EllipticCurvePrivateKey | None = None
        self._cle_lock = threading.Lock()
        self._thread: threading.Thread | None = None

    @property
    def cle(self) -> ec.EllipticCurvePrivateKey:
        with self._cle_lock:
            if self._cle is None:
                self._cle = charger_cle(self.chemin_cle)
            return self._cle

    def cle_publique(self) -> str:
        """`applicationServerKey` of the browser, base64url."""
        return b64u(point(self.cle.public_key()))

    # --- queue -----------------------------------------------------------------------------

    def alertes(self, rows: Iterable[dict]) -> None:
        """Queue the critical alerts among `rows`. Never blocks nor raises."""
        for row in rows:
            if row.get("niveau") != NIVEAU:
                continue
            try:
                self.file.put_nowait(dict(row))
            except queue.Full:
                self.abandonnes += 1
                log.error("notifications en retard : alerte %s non envoyée", row.get("id"))

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._boucle, name="push", daemon=True)
            self._thread.start()

    def _boucle(self) -> None:
        while (row := self.file.get()) is not None:
            try:
                self.envoyer_alerte(row)
            except Exception:  # the thread must survive
                log.exception("notification de l'alerte %s", row.get("id"))
            finally:
                self.file.task_done()
        self.file.task_done()

    def vider(self) -> None:
        """Send what waits, in this thread (without `start`)."""
        while True:
            try:
                row = self.file.get_nowait()
            except queue.Empty:
                return
            try:
                if row is not None:
                    self.envoyer_alerte(row)
            finally:
                self.file.task_done()

    def close(self, timeout: float = 5.0) -> None:
        if self._thread is not None:
            try:
                self.file.put(None, timeout=timeout)
            except queue.Full:
                log.warning("notifications en attente abandonnées à l'arrêt")
            self._thread.join(timeout=timeout)
            self._thread = None

    # --- sending ---------------------------------------------------------------------------

    def envoyer_alerte(self, alerte: dict) -> list[Resultat]:
        message = contenu(alerte)
        with self.sessions() as s:
            abonnements = [
                (a.endpoint, a.p256dh, a.auth) for a in s.scalars(select(m.AbonnementPush))
            ]
        out = [self.envoyer(*a, message) for a in abonnements]
        if out:
            n = sum(r.ok for r in out)
            log.info("alerte %s notifiée à %d abonnement(s) sur %d", alerte["id"], n, len(out))
        return out

    def envoyer(self, endpoint: str, p256dh: str, auth: str, message: dict) -> Resultat:
        """One notification to one subscription, its result noted in the database."""
        try:
            corps = chiffrer(
                json.dumps(message, ensure_ascii=False).encode(), unb64u(p256dh), unb64u(auth)
            )
            entetes = {
                "Authorization": f"vapid t={jeton_vapid(self.cle, endpoint, self.sujet)}, "
                f"k={self.cle_publique()}",
                "Content-Encoding": "aes128gcm",
                "Content-Type": "application/octet-stream",
                "TTL": str(TTL_S),
                "Urgency": "high",
            }
            statut = self.envoi(endpoint, corps, entetes)
            res = Resultat(statut, None if 200 <= statut < 300 else f"HTTP {statut}")
        except Exception as e:  # network, timeout, unreadable keys
            res = Resultat(None, f"{type(e).__name__}: {e}"[:200])
        return self._noter(endpoint, res)

    def _noter(self, endpoint: str, res: Resultat) -> Resultat:
        gone = res.statut in (404, 410)
        with self.sessions.begin() as s:
            a = s.scalars(select(m.AbonnementPush).where(m.AbonnementPush.endpoint == endpoint))
            a = a.first()
            if a is not None:
                if gone:
                    s.delete(a)
                elif res.ok:
                    a.dernier_succes, a.echecs, a.derniere_erreur = self.clock(), 0, None
                else:
                    a.echecs, a.derniere_erreur = a.echecs + 1, res.erreur
        if gone:
            self.supprimes += 1
            log.info("abonnement expiré supprimé (%s) : %s", res.statut, _origine(endpoint))
            return Resultat(res.statut, res.erreur, supprime=True)
        if res.ok:
            self.envoyes += 1
        else:
            self.echecs += 1
            log.warning("notification refusée par %s : %s", _origine(endpoint), res.erreur)
        return res


def _origine(endpoint: str) -> str:
    u = urlsplit(endpoint)
    return f"{u.scheme}://{u.netloc}"


def depuis_reglages(reg, sessions) -> Pousseur | None:
    """The `Pousseur` of `backend.settings` (None: `SERREIA_PUSH=0`)."""
    if not reg.push:
        log.info("notifications Web Push désactivées (SERREIA_PUSH=0)")
        return None
    if reg.env == "prod" and reg.push_sujet == PUSH_SUJET:
        log.warning("SERREIA_PUSH_SUJET absent : certains services de notification refusent %s",
                    PUSH_SUJET)  # fmt: skip
    return Pousseur(sessions, reg.push_cle(), reg.push_sujet)
