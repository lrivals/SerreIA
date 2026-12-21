"""Provisioned Grafana dashboards (backend/grafana/): layout and identifiers, then every SQL
query run on TimescaleDB with the macros of Grafana replaced (SERREIA_TEST_PG)."""

import json
import os
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

GRAFANA = Path(__file__).resolve().parents[1] / "backend" / "grafana"
DASHBOARDS = {p.stem: json.loads(p.read_text()) for p in (GRAFANA / "dashboards").glob("*.json")}
START = datetime(2026, 7, 15, 6, 0, tzinfo=UTC)
END = START + timedelta(hours=1)


def queries():
    for name, d in sorted(DASHBOARDS.items()):
        for p in d["panels"]:
            for t in p.get("targets", []):
                yield pytest.param(p, t["rawSql"], id=f"{name}/{p['id']}")
        for a in d["annotations"]["list"]:
            yield pytest.param(a, a["target"]["rawSql"], id=f"{name}/{a['name']}")


def expand(sql: str) -> str:
    """The macros used by the dashboards, as the PostgreSQL datasource expands them."""
    de, a = (f"'{t.isoformat()}'::timestamptz" for t in (START, END))
    sql = re.sub(r"\$__timeFilter\((\w+)\)", rf"\1 BETWEEN {de} AND {a}", sql)
    sql = sql.replace("$__timeFrom()", de).replace("$__timeTo()", a)
    sql = sql.replace("$__interval", "5m").replace("$zone", "z1")
    assert "$" not in sql, sql
    return sql


def test_dashboards_are_consistent():
    source = yaml.safe_load((GRAFANA / "provisioning/datasources/timescale.yaml").read_text())
    uid = source["datasources"][0]["uid"]
    assert {d["uid"] for d in DASHBOARDS.values()} == {"serreia-serre", "serreia-systeme"}
    for name, d in DASHBOARDS.items():
        ids = [p["id"] for p in d["panels"]]
        assert len(ids) == len(set(ids)), name
        cells = set()
        for p in d["panels"]:
            g = p["gridPos"]
            assert g["x"] + g["w"] <= 24, (name, p["title"])
            mine = {(x, y) for x in range(g["x"], g["x"] + g["w"])
                    for y in range(g["y"], g["y"] + g["h"])}  # fmt: skip
            assert not cells & mine, (name, p["title"])
            cells |= mine
            if p["type"] != "row":
                assert p["datasource"]["uid"] == uid, (name, p["title"])


@pytest.fixture(scope="module")
def engine():
    """TimescaleDB with one simulated hour, the controller stopped in the middle."""
    url = os.environ.get("SERREIA_TEST_PG")
    if not url:
        pytest.skip("SERREIA_TEST_PG non défini")
    from backend.db.session import make_engine
    from backend.ingestion.mqtt_ingest import Ingestor
    from backend.ingestion.veille import VeilleControleur
    from edge.controller.service import Controller
    from edge.publisher import LoopbackBus, LoopbackPublisher
    from sim.faults import Faults, parse_fault
    from sim.simulation import Simulation

    from .backend_utils import drop_db, seeded_db
    from .controller_utils import greenhouse

    drop_db(make_engine(url))
    engine, sessions = seeded_db(url, START)
    bus, clock = LoopbackBus(), {"t": START}
    ing = Ingestor(sessions, clock=lambda: clock["t"])
    ing.attach(bus)
    ctl = Controller(greenhouse(), LoopbackPublisher("pi-controller", bus))
    faults = Faults([parse_fault("deconnexion:pi-controller@20-30", START)])
    sim = Simulation(LoopbackPublisher("sim", bus), START, 1, faults, controller=ctl)
    veille = VeilleControleur(sim.pub.publish, lambda: ing.zones, lambda: clock["t"])
    veille.attach(bus)
    while sim.t < END:
        sim.step()
        clock["t"] = sim.t
        veille.tick(sim.t)
    ing.close()
    yield engine
    drop_db(engine)


def rows(engine, sql: str) -> list[dict]:
    with engine.connect() as conn:
        return [dict(r) for r in conn.exec_driver_sql(expand(sql).replace("%", "%%")).mappings()]


@pytest.mark.parametrize("panel, sql", queries())
def test_query_runs_on_timescaledb(engine, panel, sql):
    out = rows(engine, sql)
    if panel.get("targets") and panel["targets"][0]["format"] == "time_series" and out:
        assert "time" in out[0]


def _sql(name: str, title: str) -> str:
    panel = next(p for p in DASHBOARDS[name]["panels"] if p["title"].startswith(title))
    return panel["targets"][0]["rawSql"]


def test_vpd_is_the_one_of_the_controller(engine):
    from edge.controller.psychro import vpd

    out = rows(engine, _sql("serre", "VPD"))
    means = {
        type_: {r["time"]: r["valeur"] for r in rows(engine, _sql("serre", title))
                if r["metric"] == type_}
        for type_, title in (("temperature", "Température"), ("humidite", "Humidité de l'air"))
    }  # fmt: skip
    assert len(out) >= 12
    for r in out:  # the mean of p_sat(T) and p_sat of the mean differ slightly
        t, hr = means["temperature"][r["time"]], means["humidite"][r["time"]]
        assert r["VPD"] == pytest.approx(vpd(t, hr), abs=0.02)


def test_controller_outage_shows_on_the_system_dashboard(engine):
    status = [r["valeur"] for r in rows(engine, _sql("systeme", "Statut des nœuds"))
              if r["metric"] == "pi-controller"]  # fmt: skip
    assert status == [1, 0, 1, 1]  # the last one: carried to the end of the period
    messages = [r["message"] for r in rows(engine, _sql("systeme", "Alertes du système"))]
    assert any("contrôleur arrêté" in m for m in messages)
    assert any("contrôleur de retour" in m for m in messages)
    received = rows(engine, _sql("systeme", "Mesures reçues"))
    assert {"esp32-01", "esp32-03"} <= {r["metric"] for r in received}
    assert all(r["valeur"] > 0 for r in received)
