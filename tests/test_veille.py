"""Alert of the ingestion when the controller is gone (docs/18 C2, backend/ingestion/veille.py)."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from backend.api.sim import SimRunner
from backend.db import models as m
from backend.ingestion.mqtt_ingest import Ingestor
from backend.ingestion.veille import ABSENT_S, CONTROLEUR, SOURCE, VeilleControleur
from common.mqtt import encode, status_topic
from edge.controller.service import NODE
from edge.publisher import LoopbackBus
from sim.degraded import CONTROLLER_LOST_MS

from .backend_utils import seeded_db

T0 = datetime(2026, 7, 14, 8, 0, tzinfo=UTC)


class Serre:
    """A bus, the watch and a clock moved by `at` (seconds)."""

    def __init__(self, zones=("z2", "z1")):
        self.now, self.bus, self.alerts = T0, LoopbackBus(), []
        self.veille = VeilleControleur(self._publish, lambda: zones, lambda: self.now)

    def _publish(self, topic, alert):
        self.alerts.append((topic, alert))
        self.bus.publish(topic, encode(alert))

    def status(self, value: str) -> None:
        self.bus.publish(status_topic(CONTROLEUR), encode(value))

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


def test_invalid_status_is_ignored(serre):
    serre.bus.publish(status_topic(CONTROLEUR), b"\xff??")
    assert serre.at(500) == []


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
