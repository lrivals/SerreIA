"""Web Push notifications of the critical alerts (docs/18 U6, `backend/push.py`): VAPID keys,
encryption against the vector of RFC 8291, subscription routes, sending by the ingestion.
No network: the HTTP sending is replaced by a fake."""

import hashlib
import hmac
import json
import os
import stat
import struct
import threading
import time
from datetime import timedelta

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import select

from backend import push
from backend.db import models as m
from backend.ingestion.mqtt_ingest import Ingestor
from backend.ingestion.veille import SOURCE as VEILLE
from common.mqtt import Alert, alert_topic, encode

from .api_utils import make_api
from .backend_utils import T0, seeded_db

ENDPOINT = "https://push.example.com/abonnement/abc"


class Faux:
    """HTTP sending of the tests: notes every call, answers `statut` (or raises it)."""

    def __init__(self, statut=201):
        self.statut, self.appels = statut, []

    def __call__(self, endpoint: str, corps: bytes, entetes: dict) -> int:
        self.appels.append((endpoint, corps, entetes))
        if isinstance(self.statut, Exception):
            raise self.statut
        return self.statut(endpoint) if callable(self.statut) else self.statut


class Navigateur:
    """The user agent side: its keys, its subscription, and the decryption (RFC 8291)."""

    def __init__(self, endpoint: str = ENDPOINT):
        self.cle = ec.generate_private_key(ec.SECP256R1())
        self.auth = os.urandom(16)
        self.endpoint = endpoint

    def abonnement(self) -> dict:
        keys = dict(p256dh=push.b64u(push.point(self.cle.public_key())), auth=push.b64u(self.auth))
        return dict(endpoint=self.endpoint, expirationTime=None, keys=keys)

    def dechiffrer(self, corps: bytes) -> dict:
        sel, (rs, n) = corps[:16], struct.unpack("!IB", corps[16:21])
        serveur, chiffre = corps[21 : 21 + n], corps[21 + n :]
        assert rs == push.RS and len(chiffre) <= rs
        ua = push.point(self.cle.public_key())
        secret = self.cle.exchange(
            ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), serveur)
        )

        def h(k, d):
            return hmac.new(k, d, hashlib.sha256).digest()

        ikm = h(h(self.auth, secret), b"WebPush: info\x00" + ua + serveur + b"\x01")
        prk = h(sel, ikm)
        cek = h(prk, b"Content-Encoding: aes128gcm\x00\x01")[:16]
        nonce = h(prk, b"Content-Encoding: nonce\x00\x01")[:12]
        clair = AESGCM(cek).decrypt(nonce, chiffre, None)
        assert clair.endswith(b"\x02")
        return json.loads(clair[:-1])


def alerte(niveau="critique", message="z1 : gel, chauffage en panne", ts=T0, source="ctl"):
    return Alert(ts=ts, niveau=niveau, message=message, source=source)


def abonner(sessions, nav: Navigateur) -> None:
    s = nav.abonnement()
    with sessions.begin() as db:
        db.add(m.AbonnementPush(endpoint=s["endpoint"], p256dh=s["keys"]["p256dh"],
                                auth=s["keys"]["auth"], creation=T0, echecs=0))  # fmt: skip


def abonnements(sessions) -> list[m.AbonnementPush]:
    with sessions() as s:
        return list(s.scalars(select(m.AbonnementPush).order_by(m.AbonnementPush.id)))


# --- keys, encryption, VAPID ----------------------------------------------------------------


def test_keys_created_once_mode_600_then_read_again(tmp_path):
    path = tmp_path / "data" / "push_vapid.pem"
    k1 = push.charger_cle(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert path.read_bytes().startswith(b"-----BEGIN PRIVATE KEY-----")
    k2 = push.charger_cle(path)
    assert push.point(k1.public_key()) == push.point(k2.public_key())
    assert [p.name for p in path.parent.iterdir()] == ["push_vapid.pem"]  # no temporary left
    p = push.Pousseur(None, path)
    assert push.unb64u(p.cle_publique()) == push.point(k1.public_key())
    assert len(push.unb64u(p.cle_publique())) == 65


def test_keys_created_by_two_threads_at_once_are_the_same(tmp_path):
    path, cles = tmp_path / "push_vapid.pem", []
    threads = [
        threading.Thread(
            target=lambda: cles.append(push.point(push.charger_cle(path).public_key()))
        )
        for _ in range(8)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(set(cles)) == 1


def test_encryption_vector_of_rfc8291():
    """RFC 8291, appendix A: same keys and salt, same body byte for byte."""
    serveur = ec.derive_private_key(
        int.from_bytes(push.unb64u("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), "big"),
        ec.SECP256R1(),
    )
    corps = push.chiffrer(
        b"When I grow up, I want to be a watermelon",
        push.unb64u(
            "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4"
        ),
        push.unb64u("BTBZMqHH6r4Tts7J_aSIgg"),
        ephemere=serveur,
        sel=push.unb64u("DGv6ra1nlYgDCS1FRnbzlw"),
    )
    assert push.b64u(corps) == (
        "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYW"
        "AmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexS"
        "gSxsj_Qulcy4a-fN"
    )


def test_encryption_round_trip_and_size_limit():
    nav = Navigateur()
    s = nav.abonnement()["keys"]
    corps = push.chiffrer(b'{"a": 1}', push.unb64u(s["p256dh"]), push.unb64u(s["auth"]))
    assert nav.dechiffrer(corps) == {"a": 1}
    with pytest.raises(ValueError, match="trop long"):
        push.chiffrer(b"x" * 4096, push.unb64u(s["p256dh"]), push.unb64u(s["auth"]))


def test_vapid_token_is_signed_for_the_origin_of_the_push_service(tmp_path):
    key = push.charger_cle(tmp_path / "k.pem")
    jwt = push.jeton_vapid(key, ENDPOINT, "mailto:moi@example.org", maintenant=1_000_000)
    entete, claims, sig = jwt.split(".")
    assert json.loads(push.unb64u(entete)) == {"typ": "JWT", "alg": "ES256"}
    assert json.loads(push.unb64u(claims)) == {
        "aud": "https://push.example.com",
        "exp": 1_000_000 + push.JWT_S,
        "sub": "mailto:moi@example.org",
    }
    raw = push.unb64u(sig)
    der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    key.public_key().verify(der, f"{entete}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))


def test_content_of_an_alert_is_short():
    row = dict(id="abc", zone="z2", niveau="critique", message="x" * 1000, ts=T0)
    c = push.contenu(row)
    assert c["titre"] == "Alerte critique, zone z2" and c["tag"] == "abc"
    assert c["url"] == "/tableau?zone=z2" and c["zone"] == "z2"
    assert len(c["corps"]) == push.MESSAGE_MAX and c["corps"].endswith("…")
    assert c["ts"] == T0.isoformat()


# --- routes ---------------------------------------------------------------------------------


def test_public_key_and_subscription(tmp_path):
    api = make_api(tmp_path)
    c = api.client
    cle = c.get("/api/push/cle").json()["cle"]
    assert push.unb64u(cle) == push.point(
        push.charger_cle(tmp_path / "push_vapid.pem").public_key()
    )
    nav = Navigateur()
    r = c.post("/api/push/abonnements", json=nav.abonnement())
    assert r.status_code == 201
    assert r.json() == {
        "endpoint": ENDPOINT,
        "creation": api.clock["t"].isoformat(),
        "nouveau": True,
    }
    # Same endpoint again (keys renewed by the browser): one row, the new keys.
    autre = Navigateur()
    r = c.post("/api/push/abonnements", json=autre.abonnement())
    assert r.status_code == 200 and r.json()["nouveau"] is False
    [a] = abonnements(api.sessions)
    assert a.p256dh == autre.abonnement()["keys"]["p256dh"] and a.echecs == 0
    assert c.delete("/api/push/abonnements", params={"endpoint": ENDPOINT}).status_code == 204
    assert abonnements(api.sessions) == []
    # Unknown: nothing to do, same answer.
    assert c.delete("/api/push/abonnements", params={"endpoint": ENDPOINT}).status_code == 204


@pytest.mark.parametrize(
    "change",
    [
        {"endpoint": "http://push.example.com/x"},
        {"endpoint": "https://192.168.1.10/x"},
        {"endpoint": "https://[::1]/x"},
        {"endpoint": "https://localhost/x"},
        {"endpoint": "https://pi.local/x"},
        {"endpoint": "https://push.example.com/" + "x" * 1100},
        {"keys": {"p256dh": "pas-une-cle", "auth": "BTBZMqHH6r4Tts7J_aSIgg"}},
        {"keys": {"p256dh": push.b64u(b"\x04" + b"\x01" * 64), "auth": "BTBZMqHH6r4Tts7J_aSIgg"}},
        {"keys": {"auth": "BTBZMqHH6r4Tts7J_aSIgg"}},
        {"keys": None},
    ],
)
def test_subscription_is_validated(tmp_path, change):
    api = make_api(tmp_path)
    body = {**Navigateur().abonnement(), **change}
    assert api.client.post("/api/push/abonnements", json=body).status_code == 422
    assert abonnements(api.sessions) == []


def test_auth_secret_of_the_wrong_size_is_refused(tmp_path):
    api = make_api(tmp_path)
    body = Navigateur().abonnement()
    body["keys"]["auth"] = push.b64u(b"\x00" * 8)
    r = api.client.post("/api/push/abonnements", json=body)
    assert r.status_code == 422 and "16 octets" in r.text


def test_push_routes_need_the_token(tmp_path):
    api = make_api(tmp_path, password="tomate")
    c = api.client
    assert c.get("/api/push/cle").status_code == 401
    assert c.post("/api/push/abonnements", json=Navigateur().abonnement()).status_code == 401
    assert c.delete("/api/push/abonnements", params={"endpoint": ENDPOINT}).status_code == 401
    assert c.post("/api/push/test", json={"endpoint": ENDPOINT}).status_code == 401
    r = c.post("/api/auth/login", json={"mot_de_passe": "tomate", "utilisateur": "lea"})
    h = {"Authorization": f"Bearer {r.json()['jeton']}"}
    assert c.get("/api/push/cle", headers=h).status_code == 200
    r = c.post("/api/push/abonnements", json=Navigateur().abonnement(), headers=h)
    assert r.status_code == 201
    assert abonnements(api.sessions)[0].utilisateur == "lea"


def test_push_off_answers_503_and_creates_no_key(tmp_path):
    api = make_api(tmp_path, push=False)
    assert api.client.get("/api/push/cle").status_code == 503
    r = api.client.post("/api/push/abonnements", json=Navigateur().abonnement())
    assert r.status_code == 503 and "SERREIA_PUSH" in r.json()["detail"]
    assert not (tmp_path / "push_vapid.pem").exists()


def test_test_notification(tmp_path):
    api = make_api(tmp_path)
    faux = Faux()
    api.client.app.state.push.envoi = faux
    nav = Navigateur()
    api.client.post("/api/push/abonnements", json=nav.abonnement())
    r = api.client.post("/api/push/test", json={"endpoint": ENDPOINT})
    assert r.json() == {"ok": True, "statut": 201, "erreur": None, "supprime": False}
    [(endpoint, corps, entetes)] = faux.appels
    assert endpoint == ENDPOINT and nav.dechiffrer(corps)["tag"] == "essai"
    assert entetes["Content-Encoding"] == "aes128gcm" and entetes["Urgency"] == "high"
    assert entetes["TTL"] == str(push.TTL_S)
    cle = api.client.get("/api/push/cle").json()["cle"]
    assert entetes["Authorization"].startswith("vapid t=") and entetes["Authorization"].endswith(
        f", k={cle}"
    )
    assert abonnements(api.sessions)[0].dernier_succes is not None
    # Expired at the push service: deleted.
    faux.statut = 410
    r = api.client.post("/api/push/test", json={"endpoint": ENDPOINT})
    assert r.json() == {"ok": False, "statut": 410, "erreur": "HTTP 410", "supprime": True}
    assert abonnements(api.sessions) == []
    assert api.client.post("/api/push/test", json={"endpoint": ENDPOINT}).status_code == 404


# --- sending by the ingestion ---------------------------------------------------------------


def _ingestion(tmp_path, faux, n=1, url="sqlite://", **kw):
    _, sessions = seeded_db(url)
    p = push.Pousseur(sessions, tmp_path / "push_vapid.pem", envoi=faux, **kw)
    navs = [Navigateur(f"https://push.example.com/n{i}") for i in range(n)]
    for nav in navs:
        abonner(sessions, nav)
    ing = Ingestor(sessions, nouvelles_critiques=p.alertes)
    return sessions, p, ing, navs


def _send(ing, a, zone="z1"):
    ing.on_message(alert_topic(zone), encode(a))
    ing.flush()


def test_critical_alert_sent_to_every_subscription_once(tmp_path):
    faux = Faux()
    sessions, p, ing, navs = _ingestion(tmp_path, faux, n=2)
    a = alerte()
    _send(ing, a)
    p.vider()
    assert sorted(e for e, _, _ in faux.appels) == sorted(n.endpoint for n in navs)
    nav = {n.endpoint: n for n in navs}
    for endpoint, corps, _ in faux.appels:
        c = nav[endpoint].dechiffrer(corps)
        assert c["titre"] == "Alerte critique, zone z1" and c["corps"] == a.message
        assert c["url"] == "/tableau?zone=z1" and len(c["tag"]) == 32
    assert all(x.dernier_succes is not None for x in abonnements(sessions))
    # Delivered again (QoS 1, retained message): already known, not sent again.
    _send(ing, a)
    ing.on_message(alert_topic("z1"), encode(a))
    ing.on_message(alert_topic("z1"), encode(a))  # twice in the same batch: once
    ing.flush()
    p.vider()
    assert len(faux.appels) == 2
    assert p.envoyes == 2


def test_only_critical_alerts_are_sent(tmp_path):
    faux = Faux()
    sessions, p, ing, _ = _ingestion(tmp_path, faux)
    _send(ing, alerte("info", "contrôleur de retour"))
    _send(ing, alerte("warning", "HR haute"))
    p.vider()
    assert faux.appels == []
    p.alertes([dict(id="x", zone="z1", niveau="warning", message="m", ts=T0)])
    assert p.file.empty()


def test_alert_of_the_controller_watch_is_sent(tmp_path):
    """veille.py publishes its `critique` on the bus; the ingestion writes it and notifies."""
    faux = Faux()
    sessions, p, ing, [nav] = _ingestion(tmp_path, faux)
    _send(ing, alerte(message="z1 : contrôleur arrêté depuis 2 min", source=VEILLE))
    p.vider()
    [(_, corps, _)] = faux.appels
    assert "contrôleur arrêté" in nav.dechiffrer(corps)["corps"]


def test_gone_subscription_deleted_other_failures_counted(tmp_path):
    def statut(endpoint):
        return {"n0": 410, "n1": 404, "n2": 500}[endpoint.rsplit("/", 1)[1]]

    faux = Faux(statut)
    sessions, p, ing, _ = _ingestion(tmp_path, faux, n=3)
    _send(ing, alerte())
    p.vider()
    [reste] = abonnements(sessions)
    assert reste.endpoint.endswith("/n2") and reste.echecs == 1
    assert reste.derniere_erreur == "HTTP 500" and reste.dernier_succes is None
    assert (p.supprimes, p.echecs) == (2, 1)
    faux.statut = OSError("réseau coupé")
    _send(ing, alerte(ts=T0 + timedelta(minutes=1)))
    p.vider()
    [reste] = abonnements(sessions)
    assert reste.echecs == 2 and "réseau coupé" in reste.derniere_erreur
    faux.statut = 201
    _send(ing, alerte(ts=T0 + timedelta(minutes=2)))
    p.vider()
    [reste] = abonnements(sessions)
    assert reste.echecs == 0 and reste.derniere_erreur is None


def test_slow_push_service_never_blocks_the_ingestion(tmp_path):
    libere = threading.Event()

    def lent(endpoint):
        libere.wait(10)
        return 201

    faux = Faux(lent)
    # A file: the in-memory database is one connection, shared by the threads.
    url = f"sqlite:///{tmp_path / 'serre.db'}"
    sessions, p, ing, _ = _ingestion(tmp_path, faux, url=url, file_max=2)
    p.start()
    try:
        t = time.monotonic()
        for i in range(6):  # one being sent, two waiting, three dropped
            _send(ing, alerte(ts=T0 + timedelta(minutes=i)))
        assert time.monotonic() - t < 2.0
        with sessions() as s:
            assert len(s.scalars(select(m.Alerte)).all()) == 6  # all written
        assert p.abandonnes >= 3
    finally:
        libere.set()
        p.close()
    assert 1 <= len(faux.appels) <= 3


def test_failing_notification_never_stops_the_ingestion(tmp_path):
    _, sessions = seeded_db()

    def casse(rows):
        raise RuntimeError("panne du pousseur")

    ing = Ingestor(sessions, nouvelles_critiques=casse)
    _send(ing, alerte())
    _send(ing, alerte("info", "ok"))
    with sessions() as s:
        assert len(s.scalars(select(m.Alerte)).all()) == 2
    assert ing.ecrits == 2


def test_ingestion_without_push_unchanged(tmp_path):
    _, sessions = seeded_db()
    ing = Ingestor(sessions)
    _send(ing, alerte())
    assert ing.ecrits == 1


def test_settings_of_push(monkeypatch, tmp_path):
    from backend.settings import ReglagesInvalides, reglages

    for k in list(os.environ):
        if k.startswith("SERREIA_"):
            monkeypatch.delenv(k)
    r = reglages()
    assert r.push and r.push_sujet == "mailto:serreia@localhost"
    assert r.push_cle() == r.ui_secret.with_name("push_vapid.pem")
    monkeypatch.setenv("SERREIA_UI_SECRET", str(tmp_path / "s" / "ui_secret.key"))
    monkeypatch.setenv("SERREIA_PUSH_SUJET", "https://serre.example.org")
    r = reglages()
    assert r.push_cle() == tmp_path / "s" / "push_vapid.pem"
    assert push.depuis_reglages(r, None).sujet == "https://serre.example.org"
    monkeypatch.setenv("SERREIA_PUSH", "0")
    assert push.depuis_reglages(reglages(), None) is None
    monkeypatch.setenv("SERREIA_PUSH_SUJET", "moi@example.org")
    with pytest.raises(ReglagesInvalides, match="SERREIA_PUSH_SUJET"):
        reglages()
