"""Harvests and consumption per kg (docs/22 L15)."""

from datetime import timedelta

import pytest
from sqlalchemy import select

from backend.db import models as m
from common.mqtt import ActuatorState, state_topic

from .api_utils import make_api
from .backend_utils import T0

JOUR = T0.date()  # T0 is in the morning: same day in local time


@pytest.fixture
def api(tmp_path):
    return make_api(tmp_path, now=T0 + timedelta(hours=1))


def recolte(api, masse_g=500.0, plante="tomate-1", **kw):
    return api.client.post("/api/recoltes", json={"plante_id": plante, "masse_g": masse_g, **kw})


def test_harvest_is_recorded_listed_and_deleted(api):
    c = api.client
    r = recolte(api, notes="première grappe")
    assert r.status_code == 201
    got = r.json()
    assert got["jour"] == str(JOUR) and got["zone"] == "z1" and got["emplacement_id"] == "z1-A1"
    assert recolte(api, 120, "laitue-1", jour=str(JOUR - timedelta(days=3))).json()["zone"] == "z2"
    assert [x["plante_id"] for x in c.get("/api/recoltes").json()] == ["tomate-1", "laitue-1"]
    assert len(c.get("/api/recoltes", params={"zone": "z2"}).json()) == 1
    assert len(c.get("/api/recoltes", params={"plante": "tomate-1"}).json()) == 1
    assert len(c.get("/api/recoltes", params={"du": str(JOUR)}).json()) == 1
    assert len(c.get("/api/recoltes", params={"au": str(JOUR - timedelta(days=1))}).json()) == 1
    assert c.delete(f"/api/recoltes/{got['id']}").status_code == 204
    assert c.delete(f"/api/recoltes/{got['id']}").status_code == 404
    assert len(c.get("/api/recoltes").json()) == 1


def test_harvest_refusals(api):
    assert recolte(api, plante="cactus-1").status_code == 404
    assert recolte(api, 0).status_code == 422
    assert recolte(api, jour=str(JOUR + timedelta(days=1))).status_code == 422
    api.client.post("/api/plantes", json={"id": "tomate-9", "espece": "tomate", "stade": "semis"})
    r = recolte(api, plante="tomate-9")
    assert r.status_code == 422 and "jamais placée" in r.json()["detail"]


def test_harvest_stays_in_the_zone_of_its_day(api):
    """The plant moves to another zone the next day: the harvest counts where it grew."""
    with api.sessions.begin() as s:
        a = s.scalars(select(m.Affectation).where(m.Affectation.plante_id == "tomate-1")).one()
        a.debut = T0 - timedelta(days=5)
        s.add(m.Emplacement(id="z2-B1", zone_id="z2", code="B1", mode_culture="terre"))
    api.at(T0 + timedelta(days=1))
    r = api.client.post("/api/plantes/tomate-1/deplacer", json={"emplacement": "z2-B1"})
    assert r.status_code == 200
    assert recolte(api, jour=str(JOUR)).json()["zone"] == "z1"
    assert recolte(api).json()["zone"] == "z2"
    # Before its first assignment: the first place it is known to have had.
    assert recolte(api, jour=str(JOUR - timedelta(days=30))).json()["emplacement_id"] == "z1-A1"


def test_consumption_per_kg(api):
    """Heating 1500 W for 1 h: 1.5 kWh for 0.5 kg."""
    c = api.client
    conso = lambda **p: c.get("/api/consommation", params=p).json()["recolte"]  # noqa: E731
    api.send(state_topic("z1", "chauffage"), ActuatorState(ts=T0, action="on"))
    assert conso() == {"nombre": 0, "kg": 0, "par_kg": None}
    recolte(api, 300)
    recolte(api, 200)
    recolte(api, 1000, jour=str(JOUR - timedelta(days=60)))  # out of the week
    r = conso(periode="semaine", zone="z1")
    assert r["nombre"] == 2 and r["kg"] == 0.5
    assert r["par_kg"]["kwh"] == pytest.approx(3.0)
    assert r["par_kg"]["mj"] == pytest.approx(10.8)
    assert conso(periode="semaine", zone="z2")["par_kg"] is None
    long = conso(periode="trimestre", zone="z1")
    assert long["kg"] == 1.5 and long["par_kg"]["kwh"] == pytest.approx(1.0)
    with api.sessions.begin() as s:
        s.scalars(select(m.Serre)).one().tarif_kwh = None
    assert conso(periode="semaine", zone="z1")["par_kg"]["cout"] is None
