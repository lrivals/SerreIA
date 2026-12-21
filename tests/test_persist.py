"""Controller state kept across restarts (docs/18 C3, edge/controller/persist.py): round
trip, atomic write, snapshot too old or corrupt ignored, history in SQLite with rotation,
snapshot written at the stop (SIGTERM)."""

import json
import logging
import os
import signal
import sqlite3
import threading
from datetime import timedelta

from edge.controller import persist
from edge.controller.persist import HISTORY_DB, SNAPSHOT, Store
from edge.controller.service import Controller, serve
from edge.controller.state import GreenhouseState, Infection

from .controller_utils import NOON, feed, feed_captures, greenhouse, minutes, set_actuator


def controller() -> Controller:
    return Controller(greenhouse())


def busy(now=NOON) -> Controller:
    """A controller with readings, light, an actuator, a proposal and its alert."""
    ctl = controller()
    st = ctl.state
    for i in range(13):  # one hour of light: a DLI and a last lux
        t = now - minutes(60 - 5 * i)
        feed(st, "z1", "lux", 30_000, t)
        feed(st, "z1", "temperature", 24.0 + i / 10, t)
        feed(st, "z1", "humidite", 70.0, t)
    set_actuator(st, "z1", "ventilo", "on", now - minutes(3))
    feed_captures(st, "z1", "tomate/virus/mosaique", now - minutes(20))
    ctl.tick(now)
    return ctl


def dumps(decisions: dict) -> dict:
    return {k: d.model_dump(mode="json") for k, d in decisions.items()}


def restarted(tmp_path, now, **kw) -> tuple[Controller, bool]:
    ctl = controller()
    return ctl, Store(tmp_path, **kw).load(ctl, now)


def test_round_trip(tmp_path):
    ctl = busy()
    assert ctl.proposals and ctl.alerts and ctl.latched
    ctl.state.zone("z1").owner["ventilo"] = "climat.humidite.ventilation"
    ctl.state.zone("z1").heating_no_effect = True
    ctl.state.zone("z1").t_limite = "min"  # T° alert held by its hysteresis (docs/18 S4)
    infection = Infection(NOON - minutes(600), 0.15, NOON, None)  # days long (docs/22 L5)
    ctl.state.zone("z1").infections["mildiou/concombre"] = infection
    ctl.state.zone("z1").irrigation_due["sec"] = NOON - minutes(60)
    ctl.done["dec-deja-faite"] = None
    assert Store(tmp_path).save(ctl, NOON)

    new, ok = restarted(tmp_path, NOON + minutes(3))
    assert ok
    assert new.proposals.keys() == ctl.proposals.keys()
    assert dumps(new.issued) == dumps(ctl.issued)
    assert new.alerts == ctl.alerts and new.latched == ctl.latched
    assert list(new.done) == list(ctl.done)
    assert new.factory.counters == ctl.factory.counters
    a, b = ctl.state.zone("z1"), new.state.zone("z1")
    assert b.dli == a.dli > 0 and b.dli_day == a.dli_day and b._last_lux == a._last_lux
    assert b.readings == a.readings and b.actuators == a.actuators
    assert b.owner == a.owner and b.first_tick == a.first_tick
    assert b.t_limite == a.t_limite == "min"
    assert b.heating_no_effect
    assert b.irrigation_due == a.irrigation_due and "sec" in b.irrigation_due
    assert b.infections == {"mildiou/concombre": infection}
    assert {k: list(v) for k, v in b.history.items()} == {k: list(v) for k, v in a.history.items()}
    assert list(b.vision) == list(a.vision)
    t = NOON + minutes(3)
    assert b.recent("temperature", t, minutes(10)) == a.recent("temperature", t, minutes(10))

    # The proposal and its alert are not published again by the restarted controller.
    out = new.tick(NOON + minutes(3))
    kinds = [topic.rsplit("/", 1)[-1] for topic, _ in out]
    assert "alerte" not in kinds
    assert not [m for _, m in out if getattr(m, "statut", None) == "proposee"]


def test_without_state_the_alert_comes_back(tmp_path):
    """The control case of the round trip: an empty controller publishes everything again."""
    ctl = busy()
    ctl.tick(NOON + minutes(3))  # the alert is already open: nothing new
    fresh = controller()
    fresh.state = ctl.state
    out = fresh.tick(NOON + minutes(3))
    assert any(topic.endswith("/alerte") for topic, _ in out)


def test_periodic_save(tmp_path):
    ctl = busy()
    ctl.persist = Store(tmp_path)
    ctl.persist.last_save = NOON
    ctl.tick(NOON + timedelta(seconds=30))
    assert not (tmp_path / SNAPSHOT).exists()
    ctl.tick(NOON + timedelta(seconds=60))
    assert json.loads((tmp_path / SNAPSHOT).read_text())["ts"] == (NOON + minutes(1)).isoformat()


def test_atomic_write(tmp_path, monkeypatch, caplog):
    ctl, store = busy(), Store(tmp_path)
    assert store.save(ctl, NOON)
    before = (tmp_path / SNAPSHOT).read_text()

    def crash(src, dst):
        raise OSError("disque plein")

    monkeypatch.setattr(persist.os, "replace", crash)
    ctl.alerts["z1/autre"] = ("z1", None)
    with caplog.at_level(logging.WARNING):
        assert not store.save(ctl, NOON + minutes(1))  # never raised
    assert "non écrit" in caplog.text
    assert (tmp_path / SNAPSHOT).read_text() == before  # the old snapshot, whole
    assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []


def test_snapshot_too_old_or_in_the_future_is_ignored(tmp_path, caplog):
    ctl = busy()
    Store(tmp_path).save(ctl, NOON)
    with caplog.at_level(logging.WARNING):
        new, ok = restarted(tmp_path, NOON + timedelta(hours=7))
    assert not ok and "ignoré" in caplog.text
    assert not new.proposals and not new.alerts and new.state.zone("z1").dli == 0
    # The history carries its time: it is read back anyway.
    assert new.state.zone("z1").history["temperature"]

    new, ok = restarted(tmp_path, NOON + timedelta(hours=7), max_age=timedelta(hours=8))
    assert ok and new.proposals
    new, ok = restarted(tmp_path, NOON - timedelta(hours=1))  # clock not set yet
    assert not ok


def test_corrupt_snapshot_is_ignored(tmp_path, caplog):
    (tmp_path / SNAPSHOT).write_text("{pas du json")
    with caplog.at_level(logging.WARNING):
        new, ok = restarted(tmp_path, NOON)
    assert not ok and "illisible" in caplog.text

    # Valid JSON, wrong content: nothing is applied, not even the part before the error.
    raw = persist.snapshot(busy(), NOON)
    raw["zones"]["z1"]["dli"] = "beaucoup"
    (tmp_path / SNAPSHOT).write_text(json.dumps(raw))
    new, ok = restarted(tmp_path, NOON)
    assert not ok and not new.alerts and not new.proposals

    raw["version"] = 99
    (tmp_path / SNAPSHOT).write_text(json.dumps(raw))
    assert not restarted(tmp_path, NOON)[1]


def test_corrupt_history_is_set_aside(tmp_path, caplog):
    (tmp_path / HISTORY_DB).write_bytes(b"pas une base sqlite" * 100)
    with caplog.at_level(logging.WARNING):
        new, ok = restarted(tmp_path, NOON)
    assert not ok and "historique illisible" in caplog.text
    assert (tmp_path / f"{HISTORY_DB}.corrompu").exists()
    store = new.persist = Store(tmp_path)
    store.load(new, NOON)
    feed(new.state, "z1", "temperature", 20.0, NOON)
    assert store.save(new, NOON)
    rows = sqlite3.connect(tmp_path / HISTORY_DB).execute("SELECT count(*) FROM serie")
    assert rows.fetchone()[0] == 1


def test_history_is_appended_and_rotated(tmp_path):
    ctl, store = controller(), Store(tmp_path)
    store.load(ctl, NOON)
    feed(ctl.state, "z1", "temperature", 20.0, NOON)
    store.save(ctl, NOON)
    feed(ctl.state, "z1", "temperature", 21.0, NOON + minutes(1))
    store.save(ctl, NOON + minutes(1))  # only the new row
    db = sqlite3.connect(tmp_path / HISTORY_DB)
    assert db.execute("SELECT valeur FROM serie ORDER BY ts").fetchall() == [(20.0,), (21.0,)]

    later = NOON + timedelta(hours=27)
    feed(ctl.state, "z1", "temperature", 22.0, later)
    store.save(ctl, later)  # the rows older than 26 h leave the file
    assert db.execute("SELECT valeur FROM serie").fetchall() == [(22.0,)]


def test_retained_state_replayed_after_a_restart_keeps_the_history_in_order():
    st = GreenhouseState()
    set_actuator(st, "z1", "ventilo", "on", NOON - minutes(30))
    set_actuator(st, "z1", "ventilo", "off", NOON - minutes(10))
    set_actuator(st, "z1", "ventilo", "off", NOON - minutes(10))  # the retained one again
    h = st.zone("z1").history["etat_ventilo"]
    assert [t for t, _ in h] == sorted(t for t, _ in h)
    assert st.zone("z1").recent("etat_ventilo", NOON, minutes(15)) == [0.0, 0.0]


def test_sigterm_writes_the_snapshot(tmp_path):
    ctl = busy()
    ctl.persist = Store(tmp_path)
    stop = threading.Event()
    previous = signal.signal(signal.SIGTERM, lambda *_: stop.set())  # as in service.main
    try:
        worker = threading.Thread(target=serve, args=(ctl, 3600.0, stop))
        worker.start()
        os.kill(os.getpid(), signal.SIGTERM)
        worker.join(timeout=10)
    finally:
        signal.signal(signal.SIGTERM, previous)
    assert not worker.is_alive() and ctl.stopped
    raw = json.loads((tmp_path / SNAPSHOT).read_text())
    assert set(raw["alerts"]) == set(ctl.alerts)
    assert ctl.tick(NOON + minutes(5)) == []  # stopped: no more tick
