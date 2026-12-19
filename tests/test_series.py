"""Series aggregated in SQL (docs/18 D4) against the former Python computation
(`_resample` of `backend/agent/tools.py`, copied below), and the continuous aggregates of
revision 0003 (D2) against the raw computation, on TimescaleDB when `SERREIA_TEST_PG` is
set (`make test-pg`; the tables of that database are dropped).

Tolerance: 1e-9 on the values (the order of the float sums differs), 1 µs on the bucket
stamps (the SQL width is a whole number of microseconds)."""

import math
import os
import random
import time
from collections import defaultdict
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import insert

from backend.db import models as m
from backend.db.session import init_db, make_engine, make_sessions
from backend.series import AGREGATS, HOURLY_MAX, RAW_MAX, series, source_for, width

from .backend_utils import drop_db

PG = os.environ.get("SERREIA_TEST_PG")
T0 = datetime(2026, 7, 1, 0, 0, tzinfo=UTC)
TOL = 1e-9
US = timedelta(microseconds=1)


def legacy_resample(pts, debut, fin, step, max_points):
    """`backend/agent/tools.py::_resample` before D4."""
    span = (fin - debut).total_seconds()
    if step is None and len(pts) <= max_points:
        return pts
    width = max(step.total_seconds() if step else 0.0, span / max_points)
    buckets = defaultdict(list)
    for t, v in pts:
        buckets[int((t - debut).total_seconds() // width)].append(v)
    return [
        (debut + timedelta(seconds=i * width), sum(vs) / len(vs))
        for i, vs in sorted(buckets.items())
    ]


def history(days: float, every: timedelta, seed: int = 1) -> list[dict]:
    """Two series of z1 (air temperature, soil humidity on two emplacements), irregular
    (jitter of a few seconds, gaps), a few `erreur` rows, one series of z2."""
    rnd = random.Random(seed)
    rows, t = [], T0
    while t < T0 + timedelta(days=days):
        h = (t - T0).total_seconds() / 3600
        jitter = timedelta(seconds=rnd.randint(0, 9), microseconds=rnd.randint(0, 999_999))
        if rnd.random() > 0.05:  # gaps
            for cap, zone, typ, emp, v, u in (
                ("t1", "z1", "temperature", None, 20 + 5 * math.sin(h / 24 * 2 * math.pi), "°C"),
                ("s1", "z1", "humidite_sol", "z1-A1", 40 + rnd.uniform(-3, 3), "%"),
                ("s2", "z1", "humidite_sol", "z1-A2", 55 + rnd.uniform(-3, 3), "%"),
                ("t2", "z2", "temperature", None, 15.0, "°C"),
            ):
                rows.append(dict(ts=t + jitter, capteur_id=cap, zone=zone, type=typ, noeud="n",
                                 emplacement=emp, valeur=v, unite=u,
                                 qualite="erreur" if rnd.random() < 0.01 else "ok"))  # fmt: skip
        t += every
    return rows


def legacy(rows, zone, types, debut, fin, step, max_points, by_emplacement=True):
    groups = defaultdict(list)
    for r in sorted(rows, key=lambda r: r["ts"]):
        if (r["zone"] == zone and r["type"] in types and r["qualite"] != "erreur"
                and debut <= r["ts"] < fin):  # fmt: skip
            groups[(r["type"], r["emplacement"] if by_emplacement else None)].append(
                (r["ts"], r["valeur"])
            )
    return {
        k: (len(p), min(v for _, v in p), max(v for _, v in p), sum(v for _, v in p) / len(p),
            legacy_resample(p, debut, fin, step, max_points))
        for k, p in groups.items()
    }  # fmt: skip


def assert_same(got, expected):
    assert {(x.type, x.emplacement) for x in got} == set(expected)
    for x in got:
        n, lo, hi, mean, pts = expected[(x.type, x.emplacement)]
        assert (x.n, x.min, x.max) == (n, lo, hi)
        assert abs(x.moyenne - mean) < TOL
        assert len(x.points) == len(pts), (x.type, x.emplacement)
        for (t1, v1), (t2, v2) in zip(x.points, pts, strict=True):
            assert abs(t1 - t2) <= US and abs(v1 - v2) < TOL


@pytest.fixture(scope="module")
def sqlite_db():
    engine = make_engine("sqlite://")
    init_db(engine)
    rows = history(3, timedelta(minutes=1))
    with engine.begin() as conn:
        conn.execute(insert(m.Mesure), rows)
    yield make_sessions(engine), rows
    engine.dispose()


CASES = [  # (window from T0, step, max_points)
    (timedelta(hours=24), AGREGATS["moy_15min"], 500),
    (timedelta(hours=24), AGREGATS["moy_1h"], 500),
    (timedelta(hours=24), None, 500),  # brut, too many points: widened
    (timedelta(hours=24), timedelta(minutes=30), 48),  # dashboard mini-curves
    (timedelta(hours=5), None, 2000),  # brut, raw points
    (timedelta(hours=48), AGREGATS["moy_15min"], 500),
    (timedelta(hours=70, minutes=7, seconds=3), None, 333),  # width not a whole second
]


@pytest.mark.parametrize("span,step,max_points", CASES)
def test_sql_series_equal_the_former_python_computation(sqlite_db, span, step, max_points):
    sessions, rows = sqlite_db
    debut = T0 + timedelta(hours=1, seconds=17)
    fin = debut + span
    types = ["temperature", "humidite_sol"]
    with sessions() as s:
        assert_same(
            series(s, "z1", types, debut, fin, step, max_points),
            legacy(rows, "z1", types, debut, fin, step, max_points),
        )
        merged = series(s, "z1", ["humidite_sol"], debut, fin, step, max_points,
                        par_emplacement=False)  # fmt: skip
        assert_same(merged, legacy(rows, "z1", ["humidite_sol"], debut, fin, step, max_points,
                                   by_emplacement=False))  # fmt: skip
        one = series(s, "z1", ["humidite_sol"], debut, fin, step, max_points, "z1-A2")
        assert [x.emplacement for x in one] == ["z1-A2"]


def test_bucket_boundaries_and_empty_window(sqlite_db):
    sessions, _ = sqlite_db
    with sessions() as s:
        assert series(s, "z1", ["co2"], T0, T0 + timedelta(hours=1), None, 10) == []
        assert series(s, "z9", ["temperature"], T0, T0 + timedelta(hours=1), None, 10) == []
        with pytest.raises(ValueError):
            series(s, "z1", ["temperature"], T0, T0 + timedelta(days=3), None, 10,
                   source="mesure_1h")  # fmt: skip


def test_source_choice():
    def src(dialect, span):
        return source_for(dialect, T0, T0 + span)

    assert src("sqlite", timedelta(days=400)) == "mesure"
    assert src("postgresql", RAW_MAX) == "mesure"
    assert src("postgresql", RAW_MAX + timedelta(seconds=1)) == "mesure_1h"
    assert src("postgresql", HOURLY_MAX) == "mesure_1h"
    assert src("postgresql", HOURLY_MAX + timedelta(seconds=1)) == "mesure_1j"


# --- TimescaleDB ---------------------------------------------------------------------


@pytest.fixture
def pg():
    if not PG:
        pytest.skip("SERREIA_TEST_PG non défini")
    engine = make_engine(PG)
    drop_db(engine)
    init_db(engine)
    yield engine
    drop_db(engine)
    engine.dispose()


def refresh(engine):
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        for view in ("mesure_1h", "mesure_1j"):
            conn.exec_driver_sql(f"CALL refresh_continuous_aggregate('{view}', NULL, NULL)")


def test_timescale_policies(pg):
    with pg.connect() as conn:
        jobs = conn.exec_driver_sql(
            "SELECT proc_name, hypertable_name FROM timescaledb_information.jobs"
        ).all()
        caggs = conn.exec_driver_sql(
            "SELECT view_name, materialized_only FROM timescaledb_information.continuous_aggregates"
        ).all()
    procs = {(p, h) for p, h in jobs}
    assert ("policy_compression", "mesure") in procs
    assert ("policy_retention", "mesure") in procs
    assert sum(p == "policy_refresh_continuous_aggregate" for p, _ in jobs) == 2
    assert dict(caggs) == {"mesure_1h": False, "mesure_1j": False}


def test_continuous_aggregates_equal_the_raw_computation(pg):
    rows = history(10, timedelta(minutes=5), seed=2)
    with pg.begin() as conn:
        conn.execute(insert(m.Mesure), rows)
    refresh(pg)
    sessions = make_sessions(pg)
    types = ["temperature", "humidite_sol"]
    with sessions() as s:
        # Raw source on PostgreSQL (time_bucket with an origin) = the former computation.
        debut = T0 + timedelta(hours=3, seconds=17)
        fin = debut + timedelta(hours=40)
        assert source_for("postgresql", debut, fin) == "mesure"
        for step, max_points in ((AGREGATS["moy_15min"], 500), (None, 333), (None, 2000)):
            assert_same(
                series(s, "z1", types, debut, fin, step, max_points),
                legacy(rows, "z1", types, debut, fin, step, max_points),
            )
        # Aggregates over whole buckets: the same as the raw table bucketed alike.
        for name, grain, span in (("mesure_1h", timedelta(hours=1), timedelta(days=7)),
                                  ("mesure_1j", timedelta(days=1), timedelta(days=9))):  # fmt: skip
            debut = T0 + grain
            fin = debut + span
            got = series(s, "z1", types, debut, fin, None, 50, source=name)
            step = width(debut, fin, None, 50, grain)  # the aggregate rounds W to its grain
            raw = series(s, "z1", types, debut, fin, step, 50, source="mesure")
            assert len(got) == len(raw) == 3
            for a, b in zip(got, raw, strict=True):
                assert (a.type, a.emplacement, a.n, a.min, a.max) == (
                    b.type, b.emplacement, b.n, b.min, b.max
                )  # fmt: skip
                assert abs(a.moyenne - b.moyenne) < TOL
                assert [t for t, _ in a.points] == [t for t, _ in b.points]
                for (_, v1), (_, v2) in zip(a.points, b.points, strict=True):
                    assert abs(v1 - v2) < TOL
        # The API path: a 7-day window reads mesure_1h.
        fin = T0 + timedelta(days=10)
        debut = fin - timedelta(days=7)
        assert source_for("postgresql", debut, fin) == "mesure_1h"
        start = time.perf_counter()
        week = series(s, "z1", types, debut, fin, AGREGATS["moy_15min"], 500)
        elapsed = time.perf_counter() - start
        print(f"\nsérie 7 jours (mesure_1h) : {elapsed * 1000:.1f} ms")
        assert {x.n for x in week} and all(len(x.points) <= 7 * 24 + 1 for x in week)
