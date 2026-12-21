"""Bridge of the Pi's mosquitto to the server's (docs/18 M2, edge/mosquitto/pont.conf): its
topics against the contract and the ACL; then two real brokers in Docker, linked by the
generated configuration (SERREIA_TEST_BROKER=1)."""

import os
import shutil
import subprocess
import time
import uuid
from pathlib import Path

import pytest

from common.mqtt import Actuator, cmd_topic, sensor_topic, state_topic, status_topic
from common.mqtt.topics import (
    SANTE_SUBSCRIPTION,
    SUBSCRIPTIONS,
    TopicKind,
    capture_topic,
    decision_topic,
    sante_topic,
)
from tests.test_mqtt_auth import IMAGE, ROOT, _docker_ok
from tools import mqtt_passwords as mp

DECISION = decision_topic("z1")
CO2 = sensor_topic("z1", "co2")
VENTILO = cmd_topic("z1", Actuator.VENTILO)


def options(text: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for line in text.splitlines():
        if line and not line.startswith("#"):
            key, _, value = line.partition(" ")
            out.setdefault(key, []).append(value)
    return out


# --- generated configuration ---------------------------------------------------------------


def test_topics_of_the_bridge_are_those_of_the_contract():
    topics = {}
    for line in options(mp.PONT.read_text())["topic"]:
        pattern, direction, qos = line.split()
        topics[pattern] = (direction, int(qos))
    expected = {**SUBSCRIPTIONS, TopicKind.SANTE: SANTE_SUBSCRIPTION}
    assert topics == {
        pattern: ("both" if kind is TopicKind.DECISION else "out", 1)
        for kind, pattern in expected.items()
    }


def test_account_of_the_bridge_covers_its_topics_and_no_more():
    rules = set(mp.parse_acl(mp.ACL.read_text())[0][mp.PONT_USER])
    expected = set()
    for line in options(mp.PONT.read_text())["topic"]:
        pattern, direction, _ = line.split()
        expected.add(("write", pattern))
        if direction == "both":
            expected.add(("read", pattern))
    assert rules == expected


def test_address_password_and_tls():
    conf = options(mp.bridge_conf("serveur.local", "secret"))
    assert conf["address"] == ["serveur.local:1883"] and conf["remote_password"] == ["secret"]
    assert "bridge_cafile" not in conf
    conf = options(mp.bridge_conf("192.168.1.20", "secret", tls=True))
    assert conf["address"] == ["192.168.1.20:8883"]
    assert conf["bridge_cafile"] == ["/etc/mosquitto/serreia-ca.crt"]
    assert options(mp.bridge_conf("pc:1884", "x", tls=True))["address"] == ["pc:1884"]
    for address, password in (("a b", "x"), ("pc:", "x"), ("pc\ntopic #", "x"), ("pc", "a\nb")):
        with pytest.raises(ValueError):
            mp.bridge_conf(address, password)


def test_pont_conf_written_with_the_password_of_the_account(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("SERREIA_MQTT_PONT_PASSWORD", raising=False)
    assert mp.main(["--dir", str(tmp_path)]) == 0
    assert not (tmp_path / "pont.conf").exists()
    assert mp.main(["--dir", str(tmp_path), "--pont", "pc.local"]) == 0
    path = tmp_path / "pont.conf"
    assert path.stat().st_mode & 0o777 == 0o600
    password = mp.read_env(tmp_path / "credentials.env")["SERREIA_MQTT_PONT_PASSWORD"]
    assert options(path.read_text())["remote_password"] == [password]
    assert password not in capsys.readouterr().out
    with pytest.raises(SystemExit):
        mp.main(["--dir", str(tmp_path), "--pont", "pc local"])


# --- two real brokers (Docker) ---------------------------------------------------------------

needs_broker = pytest.mark.skipif(
    not _docker_ok(), reason="SERREIA_TEST_BROKER=1 et Docker requis (broker réel)"
)


def docker(*args: str) -> str:
    r = subprocess.run(["docker", *args], capture_output=True, text=True, check=False)
    assert r.returncode == 0, f"docker {args[0]} : {r.stderr}"
    return r.stdout


def until(condition, timeout: float = 45) -> bool:
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.2)
    return True


class Serre:
    """The broker of the server and the one of the Pi, with the same ACL; the Pi's has the
    bridge and does not know its account."""

    def __init__(self, tmp: Path, tls: bool):
        self.id = uuid.uuid4().hex[:8]
        self.net = f"serreia-test-pont-{self.id}"
        self.names = {b: f"{self.net}-{b}" for b in ("serveur", "pi")}
        self.creds = mp.passwords(mp.accounts(), {}, env={})
        self.clients: list = []
        tls_conf = (
            "listener 8883\n" + "".join(
                f"{k} /mosquitto/config/serreia/certs/{v}\n"
                for k, v in (("cafile", "ca.crt"), ("certfile", "serveur.crt"),
                             ("keyfile", "serveur.key"))
            )
        )  # fmt: skip
        for broker in self.names:
            d = tmp / broker
            mp.write_files(d, {u: p for u, p in self.creds.items()
                               if broker == "serveur" or u != mp.PONT_USER})  # fmt: skip
            (d / "credentials.env").unlink()
            shutil.copy(mp.ACL, d / "acl")
            (d / "acl").chmod(0o644)
            conf = (ROOT / "backend" / "mosquitto.conf").read_text()
            if broker == "serveur" and tls:
                subprocess.run([ROOT / "tools" / "mqtt_certs.sh", self.names["serveur"]],
                               env={**os.environ, "MQTT_CERTS_DIR": str(d / "certs")},
                               check=True, capture_output=True)  # fmt: skip
                conf += tls_conf
            if broker == "pi":
                pont = mp.bridge_conf(self.names["serveur"], self.creds[mp.PONT_USER], tls)
                if tls:
                    shutil.copy(tmp / "serveur" / "certs" / "ca.crt", d / "serreia-ca.crt")
                conf += pont.replace("/etc/mosquitto/", "/mosquitto/config/serreia/")
            (d / "mosquitto.conf").write_text(conf)
            (d / "mosquitto.conf").chmod(0o644)  # test passwords, read in the container
            d.chmod(0o755)
        self.tmp = tmp

    def start(self) -> None:
        docker("network", "create", self.net)
        for broker, name in self.names.items():
            docker("run", "-d", "--name", name, "--network", self.net, "-p", "127.0.0.1::1883",
                   "-v", f"{self.tmp / broker}:/mosquitto/config/serreia:ro", IMAGE,
                   "mosquitto", "-c", "/mosquitto/config/serreia/mosquitto.conf")  # fmt: skip

    def remove(self) -> None:
        for c in self.clients:
            c.loop_stop()
        for name in self.names.values():
            subprocess.run(["docker", "rm", "-f", "-v", name], capture_output=True, check=False)
        subprocess.run(["docker", "network", "rm", self.net], capture_output=True, check=False)

    def client(self, broker: str, user: str, *topics: str):
        """A connected client; `.got`: (topic, payload) received on `topics`. Subscribed at
        each connection: while the broker starts, the proxy of Docker accepts, then cuts."""
        import paho.mqtt.client as mqtt

        port = int(docker("port", self.names[broker], "1883/tcp").split()[0].rsplit(":", 1)[1])
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=uuid.uuid4().hex)
        c.username_pw_set(user, self.creds[user])
        c.reconnect_delay_set(1, 1)
        c.got, ready, wanted = [], [], max(len(topics), 1)

        def on_connect(cl, ud, flags, reason, props=None) -> None:
            ready.clear()
            if not topics and not reason.is_failure:
                ready.append(True)
            for t in topics:
                cl.subscribe(t, qos=1)

        c.on_connect = on_connect
        c.on_subscribe = lambda *a: ready.append(True)
        c.on_message = lambda cl, ud, msg: c.got.append((msg.topic, msg.payload.decode()))
        self.clients.append(c)
        c.connect_async("127.0.0.1", port, 10)
        c.loop_start()
        assert until(lambda: len(ready) == wanted, 30), docker("logs", self.names[broker])
        return c

    def linked(self, pi, server) -> None:
        """Waits until what `pi` publishes reaches `server`, and the other way."""
        n = 0

        def through() -> bool:
            nonlocal n
            n += 1
            pi.publish(DECISION, f"essai-pi-{n}", qos=1)
            server.publish(DECISION, f"essai-serveur-{n}", qos=1)
            time.sleep(0.3)
            return any(p.startswith("essai-pi") for _, p in server.got) and any(
                p.startswith("essai-serveur") for _, p in pi.got
            )

        assert until(through), docker("logs", self.names["pi"])
        time.sleep(1)  # the last trials
        pi.got.clear()
        server.got.clear()


@pytest.fixture
def serre(tmp_path, request):
    s = Serre(tmp_path, tls=getattr(request, "param", False))
    try:
        s.start()
        yield s
    finally:
        s.remove()


def send(client, topic: str, payload: str, qos: int = 1, retain: bool = False) -> None:
    client.publish(topic, payload, qos=qos, retain=retain).wait_for_publish(5)


@needs_broker
@pytest.mark.parametrize("serre", [False, True], indirect=True, ids=["clair", "tls"])
def test_bridge_relays_the_contract_and_only_decisions_come_back(serre):
    node = serre.client("pi", "esp32-04", VENTILO)
    pi = serre.client("pi", "controleur", "serre/#")
    server = serre.client("serveur", "ingestion", "serre/#")
    api = serre.client("serveur", "api", DECISION)
    controller = serre.client("pi", "controleur", DECISION)
    serre.linked(controller, api)
    time.sleep(0.5)
    for c in (node, pi, server, api, controller):
        c.got.clear()

    # Everything the Pi publishes reaches the server, once.
    send(serre.client("pi", "esp32-01"), CO2, "co2", qos=0)
    send(node, state_topic("z1", Actuator.VENTILO), "etat", retain=True)
    send(node, status_topic("esp32-04"), "online", retain=True)
    for topic in (VENTILO, capture_topic("z1"), DECISION, "serre/z1/alerte"):
        send(controller, topic, "pi")
    send(controller, sante_topic("pi-controller"), "sante", qos=0, retain=True)
    send(serre.client("pi", "camera"), "serre/z1/vision/cam-z1-a", "vision")
    assert until(lambda: len(server.got) >= 9, 10), server.got
    time.sleep(1)
    assert sorted(server.got) == sorted(pi.got) and len(server.got) == 9
    assert node.got == [(VENTILO, "pi")]

    # An answer of the API reaches the controller, once; nothing else enters the Pi.
    pi.got.clear()
    server.got.clear()
    controller.got.clear()
    send(api, DECISION, "validee")
    send(serre.client("serveur", "ingestion"), "serre/z1/alerte", "serveur")
    send(serre.client("serveur", "controleur"), VENTILO, "serveur")  # even with its account
    assert until(lambda: controller.got, 10)
    time.sleep(1)
    assert pi.got == controller.got == [(DECISION, "validee")]
    assert len(server.got) == 3  # no echo
    assert node.got == [(VENTILO, "pi")]

    # A late subscriber of the server sees the retained states.
    late = serre.client("serveur", "ingestion", "serre/#")
    assert until(lambda: len(late.got) >= 3, 10)
    assert {p for _, p in late.got} == {"etat", "online", "sante"}


@needs_broker
def test_what_the_pi_publishes_during_a_cut_of_the_server_arrives_after(serre):
    controller = serre.client("pi", "controleur", DECISION)
    api = serre.client("serveur", "api", "serre/#")
    serre.linked(controller, api)
    air = serre.client("pi", "esp32-01")
    docker("stop", serre.names["serveur"])
    for i in range(1500):  # above the default queue of mosquitto (1000)
        air.publish(CO2, str(i), qos=0)
    send(air, status_topic("esp32-01"), "online")  # after them on the same connection
    for i in range(30):  # above the messages in flight (20)
        send(controller, DECISION, f"coupure-{i}")
    # The Pi's broker waits for the subscriber: the queue is sent as soon as the bridge is back.
    docker("pause", serre.names["pi"])
    docker("start", serre.names["serveur"])
    server = serre.client("serveur", "ingestion", "serre/#")
    receive = server.on_message

    def slower_than_the_bridge(*args) -> None:  # the server's broker must keep the difference
        time.sleep(0.005)
        receive(*args)

    server.on_message = slower_than_the_bridge
    docker("unpause", serre.names["pi"])
    assert until(lambda: len(server.got) >= 1531), len(server.got)
    send(controller, DECISION, "après")
    assert until(lambda: server.got[-1] == (DECISION, "après"), 10), server.got[-1]
    readings = [p for t, p in server.got if t == CO2]
    assert readings == [str(i) for i in range(1500)]
    decisions = [p for t, p in server.got if t == DECISION]
    assert decisions == [f"coupure-{i}" for i in range(30)] + ["après"]
