"""Alert of the ingestion when the controller is gone (docs/18 C2, backend/ingestion/veille.py)."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from backend.api.sim import SimRunner
from backend.db import models as m
from backend.ingestion.mqtt_ingest import Ingestor
from backend.ingestion.veille import (
    ABSENT_S,
    CONTROLEUR,
    SOURCE,
    VeilleControleur,
    alertes_ouvertes,
)
from common.mqtt import Sante, encode, sante_topic, status_topic
from edge.controller.service import NODE
from edge.publisher import LoopbackBus
from sim.degraded import CONTROLLER_LOST_MS

from .backend_utils import seeded_db

T0 = datetime(2026, 7, 14, 8, 0, tzinfo=UTC)


class Serre:
    """A bus, the watch and a clock moved by `at` (seconds)."""

    def __init__(self, zones=("z2", "z1"), ouvertes=None):
        self.now, self.bus, self.alerts, self.connected = T0, LoopbackBus(), [], True
        self.veille = VeilleControleur(
            self._publish, lambda: zones, lambda: self.now, lambda: self.connected, ouvertes
        )

    def _publish(self, topic, alert):
        self.alerts.append((topic, alert))
        self.bus.publish(topic, encode(alert))

    def status(self, value: str) -> None:
        self.bus.publish(status_topic(CONTROLEUR), encode(value))

    def sante(self, ts: datetime | None = None) -> None:
        self.bus.publish(sante_topic(CONTROLEUR), encode(Sante(ts=ts or self.now, depuis=T0)))

    def run(self, start: int, end: int, alive: bool = True) -> list[tuple[int, str, str]]:
        """A tick every 10 s in [start, end[, preceded by new counters when `alive`:
        (time, level, message) of the alerts of z1."""
        out = []
        for s in range(start, end, 10):
            self.now, self.alerts = T0 + timedelta(seconds=s), []
            if alive:
                self.sante()
            self.veille.tick(self.now)
            out += [(s, a.niveau, a.message) for t, a in self.alerts if "/z1/" in t]
        return out

    def at(self, s: float, status: str | None = None) -> list[tuple[str, str, str]]:
        """Status received at `s`, then a tick; the alerts it published."""
        self.now, self.alerts = T0 + timedelta(seconds=s), []
        if status is not None:
            self.status(status)
        self.veille.tick(self.now)
        return [(t, a.niveau, a.message) for t, a in self.alerts]


@pytest.fixture
def serre():
    s = Serre()
    s.veille.attach(s.bus)
    return s


def test_same_node_and_delay_as_the_controller_and_the_nodes():
    assert CONTROLEUR == NODE and ABSENT_S * 1000 == CONTROLLER_LOST_MS


def test_one_alert_per_zone_after_two_minutes_then_the_return(serre):
    assert serre.at(0, "online") == []
    assert serre.at(1000, "offline") == serre.at(1119) == []
    out = serre.at(1120)
    assert [(t, n) for t, n, _ in out] == [
        ("serre/z1/alerte", "critique"),
        ("serre/z2/alerte", "critique"),
    ]
    assert out[0][2].startswith("z1 : contrôleur arrêté depuis 2 min")
    assert {a.source for _, a in serre.alerts} == {SOURCE}
    assert serre.at(1200, "offline") == serre.at(5000) == []  # once per outage
    assert serre.at(5010, "online") == []
    assert [(n, "de retour" in t) for _, n, t in serre.at(5040)] == [("info", True)] * 2
    assert serre.at(6000) == []
    assert serre.at(7000, "offline") == [] and len(serre.at(7120)) == 2  # the next outage


def test_short_restart_gives_no_alert(serre):
    serre.at(0, "online")
    assert serre.at(100, "offline") == serre.at(160, "online") == serre.at(400) == []
    assert serre.at(500, "offline") == serre.at(619) == []  # counted from this outage


def test_controller_restarted_in_a_loop_counts_as_absent(serre):
    serre.at(0, "online")
    out = []
    for s in range(100, 260, 10):  # online 10 s, offline 10 s, …
        out += serre.at(s, "offline" if s % 20 == 0 else "online")
    assert len(out) == 2 and all("arrêté" in t for _, _, t in out)


def test_never_seen_controller_and_retained_status():
    s = Serre()
    s.veille.attach(s.bus)
    assert s.at(9999) == []  # no controller on this broker: development server
    s = Serre()
    s.status("offline")  # retained, before the ingestion starts
    s.veille.attach(s.bus)
    assert s.at(119) == [] and len(s.at(120)) == 2


def attendu(ouvertes=None) -> Serre:
    """A watch that expects a controller on its broker (production)."""
    s = Serre(ouvertes=ouvertes)
    v = s.veille
    s.veille = VeilleControleur(v.publish, v.zones, v.clock, v.connecte, ouvertes, attendu=True)
    s.veille.attach(s.bus)
    return s


def test_expected_controller_never_seen_is_an_outage():
    s = attendu()
    assert s.run(0, 120, alive=False) == []
    out = s.run(120, 600, alive=False)
    assert [(t, n) for t, n, _ in out] == [(120, "critique")]  # counted from the first tick
    assert "aucun statut du contrôleur depuis 2 min" in out[0][2]
    assert s.at(700) == []  # once per outage
    assert s.at(710, "online") == []
    assert [(n, "de retour" in t) for _, n, t in s.at(740)] == [("info", True)] * 2
    assert s.run(750, 2000) == []


def test_expected_controller_seen_in_time():
    s = attendu()
    assert s.at(0) == [] and s.at(110, "online") == [] and s.run(110, 2000) == []
    s = attendu()
    s.status("offline")  # retained: the usual outage, with its own text
    out = s.run(0, 200, alive=False)
    assert len(out) == 1 and "contrôleur arrêté" in out[0][2]


def test_expected_controller_wait_restarts_after_a_disconnection_or_a_pause():
    s = attendu()
    s.run(0, 100, alive=False)
    s.connected = False
    assert s.run(100, 1000, alive=False) == []  # the ingestion is off the broker
    s.connected = True
    assert s.run(1000, 1120, alive=False) == []  # its retained status may come back
    assert len(s.run(1120, 1130, alive=False)) == 1
    s = attendu()
    s.run(0, 100, alive=False)
    assert s.run(9000, 9130, alive=False) == []  # asleep between 100 and 9000, then 9010 + 120
    assert len(s.run(9130, 9140, alive=False)) == 1


def test_expected_controller_with_an_outage_read_from_the_database():
    s = attendu(ouvertes={"z1": T0 - timedelta(hours=1), "z2": T0 - timedelta(hours=1)})
    assert s.run(0, 600, alive=False) == []  # already alerted, not again
    s.status("online")
    assert [n for _, n, _ in s.run(600, 700)] == ["info"]


def test_invalid_status_is_ignored(serre):
    serre.bus.publish(status_topic(CONTROLEUR), b"\xff??")
    assert serre.at(500) == []


def test_frozen_controller_still_connected(serre):
    serre.status("online")
    assert serre.run(0, 1000) == []
    out = serre.run(1000, 3000, alive=False)  # last counters at 990
    assert [(s, n) for s, n, _ in out] == [(1110, "critique")]
    assert "connecté mais muet depuis 2 min" in out[0][2]
    out = serre.run(3000, 3200)
    assert [(s, n) for s, n, _ in out] == [(3030, "info")]
    assert serre.run(3200, 3300) == []


def test_silent_then_stopped_is_one_outage(serre):
    """systemd kills the frozen controller, which then starts again."""
    serre.status("online")
    serre.run(0, 100)
    assert len(serre.run(100, 400, alive=False)) == 1
    serre.status("offline")
    assert serre.run(400, 600, alive=False) == []
    serre.status("online")
    assert [n for _, n, _ in serre.run(600, 700)] == ["info"]


def test_replayed_messages_are_not_a_sign_of_life(serre):
    serre.status("online")
    serre.run(0, 100)
    last = serre.now
    assert len(serre.run(100, 300, alive=False)) == 1
    serre.sante(last)  # reconnection of the ingestion: the retained messages again
    serre.status("online")
    assert serre.run(300, 600, alive=False) == []


def test_silence_not_counted_while_disconnected_or_asleep(serre):
    serre.status("online")
    serre.run(0, 100)
    serre.connected = False
    assert serre.run(100, 1000, alive=False) == []
    serre.connected = True
    assert serre.run(1000, 1100, alive=False) == []  # counted again from the reconnection
    assert serre.run(1100, 1200) == []
    assert serre.run(9000, 9100, alive=False) == []  # machine asleep between 1200 and 9000
    assert len(serre.run(9100, 9200, alive=False)) == 1


def test_controller_without_counters_is_never_silent(serre):
    serre.status("online")  # simulators
    assert serre.run(0, 1000, alive=False) == []


def test_restarted_ingestion_does_not_alert_again_and_announces_the_return():
    old = {"z1": T0 - timedelta(hours=1), "z2": T0 - timedelta(hours=1)}
    s = Serre(ouvertes=old)
    s.status("offline")
    s.veille.attach(s.bus)
    assert s.run(0, 600, alive=False) == []
    s.status("online")
    assert [n for _, n, _ in s.run(600, 700)] == ["info"]


def test_restarted_ingestion_waits_for_new_counters_of_a_silent_controller():
    s = Serre(ouvertes={"z1": T0 - timedelta(hours=1)})
    s.status("online")  # both retained
    s.sante(T0 - timedelta(hours=1))
    s.veille.attach(s.bus)
    assert s.run(0, 600, alive=False) == []  # still silent: no return, no second alert
    assert [n for _, n, _ in s.run(600, 700)] == ["info"]


def test_open_alerts_read_from_the_database():
    _, sessions = seeded_db("sqlite://", T0)
    assert alertes_ouvertes(sessions) == {}
    rows = [("z1", 0, "critique", SOURCE), ("z1", 60, "info", SOURCE), ("z1", 90, "critique", "x"),
            ("z2", 0, "info", SOURCE), ("z2", 60, "critique", SOURCE)]  # fmt: skip
    with sessions.begin() as db:
        for i, (zone, sec, niveau, source) in enumerate(rows):
            db.add(m.Alerte(id=str(i), ts=T0 + timedelta(seconds=sec), zone=zone, niveau=niveau,
                            message="", source=source))  # fmt: skip
    assert alertes_ouvertes(sessions) == {"z2": T0 + timedelta(seconds=60)}


def test_alert_stored_for_the_zones_of_the_database():
    _, sessions = seeded_db("sqlite://", T0)
    ing, s = Ingestor(sessions, clock=lambda: T0), Serre()
    s.veille.zones = lambda: ing.zones
    ing.attach(s.bus)
    s.veille.attach(s.bus)
    s.at(0, "offline")
    s.at(130)
    ing.close()
    with sessions() as db:
        rows = db.scalars(select(m.Alerte).where(m.Alerte.source == SOURCE)).all()
        assert {(r.zone, r.niveau) for r in rows} == {("z1", "critique"), ("z2", "critique")}


def test_simulation_of_the_api_watches_its_controller():
    _, sessions = seeded_db("sqlite://", T0)
    r = SimRunner(sessions, pannes=["deconnexion:pi-controller@1-10"], prefill_h=0)
    for _ in range(int(5 * 60 / r.sim.dt)):
        r.sim.step()
        r.veille.tick(r.sim.t)
    r.ingestor.close()
    with sessions() as db:
        assert db.scalars(select(m.Alerte).where(m.Alerte.source == SOURCE)).first() is not None
