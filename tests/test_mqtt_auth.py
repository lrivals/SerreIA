"""Accounts, ACL and TLS of the broker (docs/18 M2): the credentials of the clients, the rules of
backend/mosquitto/acl, the password file, the certificates; then the real broker in Docker
(SERREIA_TEST_BROKER=1)."""

import os
import re
import shutil
import ssl
import subprocess
import time
import uuid
from pathlib import Path

import pytest
import yaml

from common.mqtt import Actuator, SensorType, cmd_topic, sensor_topic, state_topic, status_topic
from common.mqtt.topics import (
    SUBSCRIPTIONS,
    alert_topic,
    capture_topic,
    decision_topic,
    vision_topic,
)
from edge.controller.service import NODE as CONTROLLER_NODE
from edge.publisher import configure, credentials
from tests.test_firmware_contract import node_envs
from tools import mqtt_passwords as mp

ROOT = Path(__file__).resolve().parents[1]
ACL = mp.parse_acl(mp.ACL.read_text())
ROLES = ("controleur", "api", "ingestion", "camera")
PONT = mp.PONT_USER  # bridge of the Pi, on the broker of the server (tests/test_mqtt_pont.py)
NODES = node_envs()  # ESP32 node id -> zone (firmware/platformio.ini)
# Client ids (status topics) of each account: edge/publisher.py, services' NODE.
CLIENT_IDS = {
    "controleur": [CONTROLLER_NODE],
    "api": ["backend-api"],
    "ingestion": ["backend-ingestion"],
    "camera": [
        yaml.safe_load((ROOT / "edge" / "config.yaml").read_text())["noeud"],
        "vision-alerts",
    ],
}


def can(user: str, access: str, topic: str) -> bool:
    return mp.allowed(ACL, user, access, topic)


def writers(topic: str) -> set[str]:
    return {u for u in mp.accounts() if can(u, "write", topic)}


# --- credentials of the clients ----------------------------------------------------------


def test_credentials_from_the_environment():
    assert credentials("api", {}) is None  # anonymous, as before
    env = {"SERREIA_MQTT_USER": "u", "SERREIA_MQTT_PASSWORD": "p"}
    assert credentials(None, env) == ("u", "p")
    assert credentials("api", env) == ("u", "p")
    env["SERREIA_MQTT_API_PASSWORD"] = "secret"
    assert credentials("api", env) == ("api", "secret")  # the role first, user = role
    env["SERREIA_MQTT_API_USER"] = "api2"
    assert credentials("api", env) == ("api2", "secret")
    assert credentials("ingestion", env) == ("u", "p")
    assert credentials("esp32-01", {"SERREIA_MQTT_ESP32_01_PASSWORD": "x"}) == ("esp32-01", "x")


def test_configure_sets_the_account_and_tls():
    class Client:
        def __init__(self):
            self.calls = []

        def username_pw_set(self, user, password):
            self.calls.append(("auth", user, password))

        def tls_set(self, ca_certs):
            self.calls.append(("tls", ca_certs))

    c = Client()
    configure(c, "controleur", {})
    assert c.calls == []
    env = {"SERREIA_MQTT_CONTROLEUR_PASSWORD": "pw", "SERREIA_MQTT_CA": "/ca.crt"}
    configure(c, "controleur", env)
    assert c.calls == [("auth", "controleur", "pw"), ("tls", "/ca.crt")]


# --- ACL ---------------------------------------------------------------------------------


def test_one_account_per_role_and_per_node():
    assert set(mp.accounts()) == {*ROLES, PONT, *NODES}
    assert "" not in ACL[0]  # no rule for anonymous clients


@pytest.mark.parametrize("zone", ["z1", "z2"])
def test_only_the_controller_commands_the_actuators(zone):
    for act in Actuator:
        # The bridge relays the commands to the record of the server, where no node listens.
        expected = {"controleur", PONT} | ({"camera"} if act is Actuator.LED else set())
        assert writers(cmd_topic(zone, act)) == expected, act
    assert writers(capture_topic(zone)) == {"controleur", PONT}
    assert [r for u, rules in ACL[0].items() for r in rules if r == ("write", "serre/+/cmd/#")] \
        == [("write", "serre/+/cmd/#")]  # fmt: skip
    assert ("write", "serre/+/cmd/#") in ACL[0]["controleur"]


def test_only_the_controller_and_the_api_publish_decisions():
    assert writers(decision_topic("z1")) == {"controleur", "api", PONT}  # PONT: relayed


def test_nodes_publish_on_their_own_topics():
    for node, env in NODES.items():
        zone, other = env["zone"], "z2" if env["zone"] == "z1" else "z1"
        assert can(node, "write", status_topic(node))
        assert not can(node, "write", status_topic(CONTROLLER_NODE))
        actuators = env["role"] == "actionneurs"  # no reading: states only
        assert can(node, "write", sensor_topic(zone, SensorType.TEMPERATURE)) is not actuators
        assert not can(node, "write", sensor_topic(other, SensorType.TEMPERATURE))
        assert not can(node, "write", cmd_topic(zone, Actuator.VENTILO))
        assert not can(node, "write", decision_topic(zone))
        assert can(node, "write", state_topic(zone, Actuator.LED)) is actuators
        assert can(node, "read", cmd_topic(zone, Actuator.LED)) is actuators
        assert not can(node, "read", cmd_topic(other, Actuator.LED))
        assert not can(node, "write", state_topic(other, Actuator.LED))


def test_services_write_their_status_and_read_what_they_subscribe():
    for role, ids in CLIENT_IDS.items():
        for cid in ids:
            assert can(role, "write", status_topic(cid)), (role, cid)
        assert not can(role, "write", status_topic("esp32-01"))
    for kind in SUBSCRIPTIONS:  # the controller, the API (live) and the ingestion
        topic = SUBSCRIPTIONS[kind].replace("+", "z1", 1).replace("+", "x")
        topic = {"serre/z1/capteur/x": sensor_topic("z1", "co2"),
                 "serre/z1/cmd/x": cmd_topic("z1", "led"),
                 "serre/z1/etat/x": state_topic("z1", "led")}.get(topic, topic)  # fmt: skip
        for role in ("controleur", "api", "ingestion"):
            assert can(role, "read", topic), (role, topic)
    for topic in (capture_topic("z1"), state_topic("z1", "led"), vision_topic("z1", "cam-z1-a"),
                  sensor_topic("z1", "humidite")):  # fmt: skip
        assert can("camera", "read", topic)
    assert can("camera", "write", vision_topic("z2", "cam-z2-a"))
    assert not can("ingestion", "write", sensor_topic("z1", "co2"))
    assert can("ingestion", "write", alert_topic("z2"))  # absent controller (docs/18 C2)
    assert not can("ingestion", "write", cmd_topic("z1", Actuator.LED))
    assert not can("ingestion", "write", decision_topic("z1"))


# --- password file -----------------------------------------------------------------------


def test_password_hash_has_the_mosquitto_format():
    h = mp.hash_password("secret", salt=b"0123456789ab")
    assert re.fullmatch(r"\$7\$101\$[A-Za-z0-9+/=]{16}\$[A-Za-z0-9+/=]{88}", h)
    assert h == mp.hash_password("secret", salt=b"0123456789ab")
    assert h != mp.hash_password("secret")


def test_passwords_kept_overridden_or_renewed(tmp_path):
    users = ["controleur", "esp32-01"]
    first = mp.passwords(users, {}, env={})
    assert len(set(first.values())) == 2
    mp.write_files(tmp_path, first)
    env_file = tmp_path / "credentials.env"
    assert env_file.stat().st_mode & 0o777 == 0o600
    previous = mp.read_env(env_file)
    assert previous["SERREIA_MQTT_ESP32_01_USER"] == "esp32-01"
    assert mp.passwords(users, previous, env={}) == first
    env = {"SERREIA_MQTT_CONTROLEUR_PASSWORD": "fixe"}
    again = mp.passwords(users, previous, env=env, renew=True)
    assert again["controleur"] == "fixe" and again["esp32-01"] != first["esp32-01"]
    lines = (tmp_path / "passwd").read_text().splitlines()
    assert [line.split(":")[0] for line in lines] == users


def test_generated_files_are_ignored_by_git():
    paths = ["backend/mosquitto/passwd", "backend/mosquitto/credentials.env",
             "backend/mosquitto/pont.conf", "backend/mosquitto/certs/ca.key",
             "firmware/include/mqtt_ca.h"]  # fmt: skip
    if shutil.which("git") is None or not (ROOT / ".git").exists():
        pytest.skip("git absent")
    out = subprocess.run(["git", "check-ignore", *paths], cwd=ROOT, capture_output=True,
                         text=True, check=False)  # fmt: skip
    assert out.stdout.split() == paths


# --- certificates ------------------------------------------------------------------------


def certs(folder: Path, *args: str, ok: bool = True) -> subprocess.CompletedProcess:
    if shutil.which("openssl") is None:
        pytest.skip("openssl absent")
    out = subprocess.run([ROOT / "tools" / "mqtt_certs.sh", *args], capture_output=True,
                         env={**os.environ, "MQTT_CERTS_DIR": str(folder)}, text=True,
                         check=False)  # fmt: skip
    assert (out.returncode == 0) is ok, out.stderr
    return out


def test_the_ca_carried_by_the_nodes_survives_a_new_address(tmp_path):
    certs(tmp_path, "192.168.1.10")
    ca, cert = (tmp_path / "ca.crt").read_text(), (tmp_path / "serveur.crt").read_text()
    certs(tmp_path, "192.168.1.20", "pi.local")
    assert (tmp_path / "ca.crt").read_text() == ca
    assert (tmp_path / "serveur.crt").read_text() != cert
    for option, name in (("-verify_ip", "192.168.1.20"), ("-verify_hostname", "pi.local")):
        subprocess.run(["openssl", "verify", "-CAfile", tmp_path / "ca.crt", option, name,
                        tmp_path / "serveur.crt"], check=True, capture_output=True)  # fmt: skip
    # The header of the firmware holds the same PEM, line for line.
    header = (tmp_path / "mqtt_ca.h").read_text()
    assert "".join(re.findall(r'^    "(.*)\\n";?$', header, re.M)) == ca.replace("\n", "")
    assert header.count(";") == 1 and header.endswith('-----\\n";\n')

    (tmp_path / "ca.key").unlink()  # never a new CA by accident
    assert "ca.key absent" in certs(tmp_path, "192.168.1.20", ok=False).stderr
    assert (tmp_path / "ca.crt").read_text() == ca
    certs(tmp_path, "--renouveler", "192.168.1.20")
    assert (tmp_path / "ca.crt").read_text() != ca


# --- the real broker (Docker) ------------------------------------------------------------

IMAGE = "eclipse-mosquitto:2.0.20"  # the image of backend/docker-compose.yml


def _docker_ok() -> bool:
    if os.environ.get("SERREIA_TEST_BROKER") != "1" or shutil.which("docker") is None:
        return False
    return subprocess.run(["docker", "info"], capture_output=True, check=False).returncode == 0


def _port(name: str, port: int) -> int:
    out = subprocess.run(["docker", "port", name, f"{port}/tcp"], check=True,
                         capture_output=True, text=True).stdout  # fmt: skip
    return int(out.split()[0].rsplit(":", 1)[1])


@pytest.fixture(scope="module")
def tls_broker(tmp_path_factory):
    """mosquitto with backend/mosquitto.conf, the versioned ACL and fresh passwords."""
    conf_dir = tmp_path_factory.mktemp("mosquitto")
    conf_dir.chmod(0o755)  # read by the mosquitto user of the container
    shutil.copy(mp.ACL, conf_dir / "acl")
    (conf_dir / "acl").chmod(0o644)
    creds = mp.passwords(mp.accounts(), {}, env={})
    mp.write_files(conf_dir, creds)
    certs(conf_dir / "certs", "127.0.0.1")
    (conf_dir / "certs").chmod(0o755)
    text = (ROOT / "backend" / "mosquitto.conf").read_text()
    text, n = re.subn(r"^#(listener 8883|(?:ca|cert|key)file )", r"\1", text, flags=re.M)
    assert n == 4  # the optional TLS listener
    (conf_dir / "mosquitto.conf").write_text(text)
    (conf_dir / "mosquitto.conf").chmod(0o644)
    name = f"serreia-test-broker-{uuid.uuid4().hex[:8]}"
    subprocess.run(
        ["docker", "run", "-d", "--rm", "--name", name, "-p", "127.0.0.1::1883",
         "-p", "127.0.0.1::8883", "-v", f"{conf_dir}:/mosquitto/config/serreia:ro", IMAGE,
         "mosquitto", "-c", "/mosquitto/config/serreia/mosquitto.conf"],
        check=True, capture_output=True,
    )  # fmt: skip
    try:
        port, tls_port = (_port(name, p) for p in (1883, 8883))
        deadline = time.monotonic() + 20
        while _connect(port, "controleur", creds["controleur"]) != 0:
            if time.monotonic() > deadline:
                logs = subprocess.run(["docker", "logs", name], capture_output=True, text=True)
                pytest.fail(f"broker absent : {logs.stdout}{logs.stderr}")
            time.sleep(0.3)
        yield port, creds, tls_port, conf_dir / "certs"
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)


@pytest.fixture(scope="module")
def broker(tls_broker):
    return tls_broker[:2]


def _client(port: int, user: str | None, password: str | None, client_id: str | None = None):
    import paho.mqtt.client as mqtt

    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id or uuid.uuid4().hex)
    if user is not None:
        c.username_pw_set(user, password)
    c.connect("127.0.0.1", port, 10)
    return c


def _connect(port: int, user: str | None, password: str | None) -> int:
    """CONNACK reason (0: accepted), or -1 when the broker does not answer."""
    result = []
    try:
        c = _client(port, user, password)
    except OSError:
        return -1
    c.on_connect = lambda cl, ud, flags, rc, props=None: result.append(rc.value)
    c.loop_start()
    deadline = time.monotonic() + 5
    while not result and time.monotonic() < deadline:
        time.sleep(0.05)
    c.loop_stop()
    c.disconnect()
    return result[0] if result else -1


def _received(port, creds, sub_user, pub_user, topic, payload=b"{}") -> bool:
    """Whether a message published by `pub_user` on `topic` reaches `sub_user`."""
    got = []
    sub = _client(port, sub_user, creds[sub_user])
    sub.on_message = lambda cl, ud, msg: got.append(msg.topic)
    subscribed = []
    sub.on_subscribe = lambda *a: subscribed.append(True)
    sub.loop_start()
    sub.subscribe(topic, qos=1)
    deadline = time.monotonic() + 5
    while not subscribed and time.monotonic() < deadline:
        time.sleep(0.05)
    pub = _client(port, pub_user, creds[pub_user])
    pub.loop_start()
    pub.publish(topic, payload, qos=1).wait_for_publish(5)
    time.sleep(0.5)
    for c in (pub, sub):
        c.loop_stop()
        c.disconnect()
    return got == [topic]


needs_broker = pytest.mark.skipif(
    not _docker_ok(), reason="SERREIA_TEST_BROKER=1 et Docker requis (broker réel)"
)


@needs_broker
def test_broker_refuses_anonymous_and_wrong_passwords(broker):
    port, creds = broker
    assert _connect(port, None, None) != 0
    assert _connect(port, "controleur", "faux") != 0
    assert _connect(port, "inconnu", creds["controleur"]) != 0
    for user in ("controleur", "ingestion", "esp32-04"):
        assert _connect(port, user, creds[user]) == 0, user


@needs_broker
def test_broker_applies_the_acl(broker):
    port, creds = broker
    cmd = cmd_topic("z1", Actuator.VENTILO)
    assert not _received(port, creds, "esp32-04", "ingestion", cmd)
    assert not _received(port, creds, "esp32-04", "api", cmd)
    assert _received(port, creds, "esp32-04", "controleur", cmd)
    assert not _received(port, creds, "controleur", "ingestion", decision_topic("z1"))
    assert _received(port, creds, "controleur", "api", decision_topic("z1"))
    assert _received(port, creds, "ingestion", "esp32-01", sensor_topic("z1", "co2"))
    assert not _received(port, creds, "ingestion", "esp32-01", sensor_topic("z2", "co2"))


@needs_broker
def test_services_connect_with_their_account(broker, monkeypatch):
    """MqttPublisher with the variables of credentials.env: `online` (and its LWT) allowed."""
    from edge.publisher import MqttPublisher

    port, creds = broker
    for user, password in creds.items():
        monkeypatch.setenv(f"{mp.env_name(user)}_PASSWORD", password)
    got = []
    sub = _client(port, "ingestion", creds["ingestion"])
    sub.on_message = lambda cl, ud, msg: got.append((msg.topic, msg.payload))
    sub.loop_start()
    sub.subscribe("serre/+/status", qos=1)
    time.sleep(0.3)
    pubs = [MqttPublisher(cid, "127.0.0.1", port, role=role)
            for role, ids in CLIENT_IDS.items() for cid in ids]  # fmt: skip
    deadline = time.monotonic() + 10
    expected = {(status_topic(p.node), b"online") for p in pubs}
    while not expected <= set(got) and time.monotonic() < deadline:
        time.sleep(0.1)
    for p in pubs:
        p.close()
    sub.loop_stop()
    sub.disconnect()
    assert expected <= set(got)


@needs_broker
def test_node_connects_in_tls_and_checks_the_broker(tls_broker, tmp_path):
    """What a node with MQTT_TLS does: TLS 1.2 (the Arduino core has no 1.3), the CA of
    tools/mqtt_certs.sh, the address of the broker checked, its own account."""
    import paho.mqtt.client as mqtt

    _, creds, port, folder = tls_broker

    def connect(ca: Path, host: str = "127.0.0.1") -> bool:
        ctx = ssl.create_default_context(cafile=str(ca))
        ctx.maximum_version = ssl.TLSVersion.TLSv1_2
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="esp32-01")
        c.username_pw_set("esp32-01", creds["esp32-01"])
        c.tls_set_context(ctx)
        c.connect(host, port, 10)
        c.loop_start()
        sent = c.publish(status_topic("esp32-01"), b"online", qos=1)
        sent.wait_for_publish(5)
        c.loop_stop()
        c.disconnect()
        return sent.is_published()

    assert connect(folder / "ca.crt")
    with pytest.raises(ssl.SSLCertVerificationError):  # a name absent from the certificate
        connect(folder / "ca.crt", "localhost")
    certs(tmp_path, "127.0.0.1")
    with pytest.raises(ssl.SSLCertVerificationError):  # a broker of another CA
        connect(tmp_path / "ca.crt")
