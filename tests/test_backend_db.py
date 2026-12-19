"""Database of the greenhouse model (docs/09 §7): schema and seed from serre.yaml."""

from datetime import timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from backend.db import models as m
from backend.db.seed import grid_position, seed, serre_id
from edge.controller.config import load_greenhouse

from .backend_utils import T0, seeded_db


def count(s, model) -> int:
    return s.scalar(select(func.count()).select_from(model))


def test_seed_loads_the_configuration():
    _, sessions = seeded_db()
    with sessions() as s:
        serre = s.get(m.Serre, "maison")
        assert serre.fuseau == "Europe/Paris" and serre.tarif_kwh == 0.25
        assert serre.config_version == 1
        assert {z.id for z in s.scalars(select(m.Zone))} == {"z1", "z2"}
        assert s.get(m.Zone, "z2").cuve_id == "cuve-z2" and s.get(m.Zone, "z1").cuve_id is None
        a1 = s.get(m.Emplacement, "z1-A1")
        assert (a1.code, a1.mode_culture, a1.rangee, a1.colonne) == ("A1", "terre", 1, 1)
        tomate = s.get(m.Plante, "tomate-1")
        assert tomate.recette_id == "tomate-standard" and tomate.prioritaire
        assert "floraison" in s.get(m.Recette, "tomate-standard").stades
        led = s.get(m.Actionneur, "led-z1")
        assert (led.type, led.puissance_w, led.ppfd_max) == ("led", 240, 450)
        assert s.get(m.Actionneur, "arrosage-z1").debit_l_h == 120
        active = s.scalars(select(m.Affectation).where(m.Affectation.fin.is_(None))).all()
        assert {(a.plante_id, a.emplacement_id) for a in active} == {
            ("tomate-1", "z1-A1"),
            ("basilic-1", "z1-A2"),
            ("laitue-1", "z2-A1"),
        }


def test_seed_is_idempotent():
    _, sessions = seeded_db()
    with sessions.begin() as s:
        before = {t: count(s, t) for t in (m.Zone, m.Plante, m.Affectation, m.Actionneur)}
        seed(s, load_greenhouse(), T0 + timedelta(days=1))
    with sessions() as s:
        assert {t: count(s, t) for t in before} == before


def test_moving_a_plant_closes_its_assignment():
    _, sessions = seeded_db()
    gh = load_greenhouse()
    z1 = gh.cfg.zones[0]
    a1, a2 = z1.emplacements
    moved = z1.model_copy(
        update={
            "emplacements": [
                a1.model_copy(update={"plante": None}),
                a2.model_copy(update={"plante": a1.plante}),  # tomate-1 replaces basilic-1
            ]
        }
    )
    gh.cfg = gh.cfg.model_copy(update={"zones": [moved, gh.cfg.zones[1]]})
    later = T0 + timedelta(days=3)
    with sessions.begin() as s:
        seed(s, gh, later)
    with sessions() as s:
        rows = s.scalars(select(m.Affectation).order_by(m.Affectation.id)).all()
        active = {(a.plante_id, a.emplacement_id) for a in rows if a.fin is None}
        assert active == {("tomate-1", "z1-A2"), ("laitue-1", "z2-A1")}
        closed = {(a.plante_id, a.emplacement_id) for a in rows if a.fin is not None}
        assert closed == {("tomate-1", "z1-A1"), ("basilic-1", "z1-A2")}


def test_one_active_plant_per_emplacement():
    _, sessions = seeded_db()
    with pytest.raises(IntegrityError), sessions.begin() as s:
        s.add(m.Affectation(plante_id="basilic-1", emplacement_id="z1-A1", debut=T0))


def test_helpers():
    assert serre_id("Serre « Maison »") == "serre-maison"
    assert (
        grid_position("A1") == (1, 1)
        and grid_position("B12") == (2, 12)
        and grid_position("etagere-2") == (None, None)
    )


def test_seed_loads_the_whole_greenhouse_model():
    _, sessions = seeded_db()
    with sessions() as s:
        tomate = s.get(m.Plante, "tomate-1")
        assert tomate.variete == "Cœur de bœuf" and tomate.date_semis.isoformat() == "2026-03-01"
        pot = s.get(m.Contenant, s.get(m.Emplacement, "z1-A1").contenant_id)
        assert (pot.type, pot.volume_l, pot.drainage) == ("pot", 11, True)
        assert s.get(m.Cuve, "cuve-z2").volume_l == 60
        sht = s.get(m.Capteur, "esp32-01-humidite")
        assert (sht.materiel, sht.modele, sht.cuve_id) == ("sht41-z1", "SHT41", None)
        ph = s.get(m.Capteur, "esp32-03-ph")
        assert ph.cuve_id == "cuve-z2" and ph.etalonnage["date"] == "2026-10-01"

        def covered(cid):
            q = select(m.CapteurEmplacement.emplacement_id).where(
                m.CapteurEmplacement.capteur_id == cid
            )
            return set(s.scalars(q))

        assert covered("esp32-01-temperature") == {"z1-A1", "z1-A2"}  # "*": the whole zone
        assert covered("esp32-02-humidite_sol-z1-A2") == {"z1-A2"}  # soil probe
        regions = {
            (r.camera_id, r.emplacement_id): r.bbox for r in s.scalars(select(m.CameraRegion))
        }
        assert regions == {
            ("cam-z1-a", "z1-A1"): [0.0, 0.0, 0.5, 1.0],
            ("cam-z1-a", "z1-A2"): [0.5, 0.0, 0.5, 1.0],
            ("cam-z2-a", "z2-A1"): None,
        }
        assert s.get(m.Actionneur, "ph-down-z2").debit_ml_min == 60
        assert s.get(m.Actionneur, "brumisateur-z1").parametres["delai_min_s"] == 600
        assert s.get(m.Serre, "maison").parametres["securite"]["t_max"] == 35


def test_seed_is_idempotent_for_containers_sensors_and_cameras():
    _, sessions = seeded_db()
    tables = (m.Contenant, m.Capteur, m.CapteurEmplacement, m.Camera, m.CameraRegion)
    with sessions.begin() as s:
        before = {t: count(s, t) for t in tables}
        seed(s, load_greenhouse(), T0 + timedelta(days=1))
    with sessions() as s:
        assert {t: count(s, t) for t in tables} == before


def test_init_db_adds_columns_missing_from_an_older_table(tmp_path):
    """A database created before `disposition` (docs/13 §3) and before Alembic gets the
    column at start (initial revision, tests/test_migrations.py)."""
    from sqlalchemy import inspect

    from backend.db.session import init_db, make_engine

    engine = make_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE zone (id VARCHAR(16) PRIMARY KEY, serre_id VARCHAR(64))")
    init_db(engine)
    init_db(engine)  # idempotent
    assert "disposition" in {c["name"] for c in inspect(engine).get_columns("zone")}
