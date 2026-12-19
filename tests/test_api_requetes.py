"""Number of SQL queries of the dashboard, the plan of a zone and the list of the actuators
(docs/18 A6): bounded and independent of the number of sensors, emplacements and actuators.
On PostgreSQL when `SERREIA_TEST_PG` is set (`make test-pg`; the tables of that database
are dropped): `latest` then goes through `DISTINCT ON` instead of the join on `max(ts)`."""

import os
from datetime import timedelta

import pytest
from sqlalchemy import event, select

from backend.db import models as m
from backend.db.session import latest

from .api_utils import make_api
from .backend_utils import T0, drop_db

PG = os.environ.get("SERREIA_TEST_PG")
NOW = T0 + timedelta(hours=1)
ROUTES = ["/api/zones/z1/tableau", "/api/zones/z1/plan", "/api/actionneurs"]


@pytest.fixture(params=["sqlite"] + (["postgresql"] if PG else []))
def api(request, tmp_path):
    url = PG if request.param == "postgresql" else "sqlite://"
    if PG and request.param == "postgresql":
        from backend.db.session import make_engine

        drop_db(make_engine(PG))
    api = make_api(tmp_path, now=NOW, url=url)
    yield api
    if request.param == "postgresql":
        drop_db(api.sessions.kw["bind"])


def queries(api, path: str) -> int:
    engine = api.sessions.kw["bind"]
    n = 0

    def count(*_):
        nonlocal n
        n += 1

    event.listen(engine, "before_cursor_execute", count)
    try:
        r = api.client.get(path)
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert r.status_code == 200, r.text
    return n


def fill(s, emps: list[str], start: int) -> None:
    """For each emplacement of z1: a soil probe with a few readings (the last one in error)
    and a classification; air temperature on two probes, read two by two at the same
    instant; a few states of each actuator. Times shifted by `start` minutes."""
    for i, e in enumerate(emps):
        for k in range(3):
            ts = T0 + timedelta(minutes=10 * k + i + start)
            s.add(m.Mesure(ts=ts, capteur_id=f"esp-{e}", zone="z1", type="humidite_sol",
                           noeud="esp", emplacement=e, valeur=30.0 + k + start, unite="%",
                           qualite="erreur" if k == 2 else "ok"))  # fmt: skip
        s.add(m.VisionResultat(ts=T0 + timedelta(minutes=i + start), image_id=f"img-{e}",
                               idx=0, zone="z1", camera="cam-z1-a", emplacement_id=e,
                               modele="clf", espece="tomate", espece_conf=0.9, sante="sain",
                               sante_conf=0.9, classe="tomate/sain", classe_conf=0.9,
                               bbox=[0.1, 0.1, 0.2, 0.2], score_anomalie=0.1,
                               surface_verte_px=100))  # fmt: skip
    for k in range(4):
        s.add(m.Mesure(ts=T0 + timedelta(minutes=start + k // 2), capteur_id=f"t{start}-{k % 2}",
                       zone="z1", type="temperature", noeud="esp", emplacement=None,
                       valeur=20.0 + k, unite="°C", qualite="ok"))  # fmt: skip
    for a in s.scalars(select(m.Actionneur)):
        for k in range(3):
            s.add(m.EtatActionneur(ts=T0 + timedelta(minutes=start + k), zone=a.zone_id,
                                   actionneur=a.type, actionneur_id=a.id,
                                   action="on" if k % 2 else "off"))  # fmt: skip


def grow(api, n: int) -> None:
    """`n` more emplacements in z1 with their probes and classifications, two more
    actuators in z1, more history for every actuator."""
    c = api.client
    new = []
    for i in range(n):
        r = c.post("/api/emplacements", json={"zone_id": "z1", "code": f"C{i + 1}",
                                              "mode_culture": "terre"})  # fmt: skip
        assert r.status_code == 201, r.text
        new.append(r.json()["id"])
    for typ in ("pompe_ph_down", "pompe_nutri_a"):
        r = c.post("/api/actionneurs", json={"id": f"{typ}-z1", "zone_id": "z1", "type": typ,
                                             "noeud": "esp32-05"})  # fmt: skip
        assert r.status_code == 201, r.text
    with api.sessions.begin() as s:
        fill(s, new, 10)


def test_query_count_independent_of_size(api):
    with api.sessions.begin() as s:
        fill(s, ["z1-A1", "z1-A2"], 0)
    before = {p: queries(api, p) for p in ROUTES}
    small = {p: api.client.get(p).json() for p in ROUTES}
    grow(api, 6)
    after = {p: queries(api, p) for p in ROUTES}
    assert after == before
    assert max(after.values()) <= 15, after

    tableau = api.client.get("/api/zones/z1/tableau").json()
    assert len(tableau["mesures"]) > len(small["/api/zones/z1/tableau"]["mesures"])
    tiles = {(t["type"], t["emplacement"]): t for t in tableau["mesures"]}
    # the last valid reading, not the one in error
    assert tiles[("humidite_sol", "z1-C1")]["valeur"] == 41.0
    assert tiles[("temperature", None)]["valeur"] == 22.0  # same instant: first probe
    states = {a["id"]: a["etat"] for a in tableau["actionneurs"]}
    assert states["ventilo-z1"]["action"] == "off" and states["pompe_ph_down-z1"]["action"] == "off"
    plan = {e["id"]: e for e in api.client.get("/api/zones/z1/plan").json()["emplacements"]}
    assert plan["z1-C6"]["vision"]["image_id"] == "img-z1-C6"
    assert plan["z1-A1"]["contenant"]["volume_l"] == 11


def test_latest_matches_one_query_per_group(api):
    with api.sessions.begin() as s:
        fill(s, ["z1-A1", "z1-A2"], 0)
        fill(s, ["z1-A1"], 5)
    M = m.Mesure
    with api.sessions() as s:
        got = {
            (x.type, x.emplacement): (x.ts, x.valeur)
            for x in latest(
                s,
                M,
                [M.type, M.emplacement],
                M.zone == "z1",
                M.qualite != "erreur",
                tiebreak=(M.capteur_id,),
            )  # fmt: skip
        }
        expected = {}
        for typ, emp in s.execute(select(M.type, M.emplacement).distinct()):
            q = select(M).where(M.zone == "z1", M.qualite != "erreur", M.type == typ)
            q = q.where(M.emplacement.is_(None) if emp is None else M.emplacement == emp)
            x = s.scalars(q.order_by(M.ts.desc(), M.capteur_id).limit(1)).first()
            if x is not None:
                expected[(typ, emp)] = (x.ts, x.valeur)
    assert got == expected and ("temperature", None) in got
