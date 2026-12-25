"""Alembic migrations (docs/18 D1, D3, D6): the migrated schema equals the models, the
revisions go down and up again, and a database created before Alembic is adopted without
losing its data. On SQLite, and on PostgreSQL + TimescaleDB when `SERREIA_TEST_PG` is set
(`make test-pg`; the tables of that database are dropped)."""

import os
from datetime import UTC, datetime

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text

from backend.db import models as m
from backend.db.session import alembic_config, include_object, init_db, make_engine

from .backend_utils import drop_db

PG = os.environ.get("SERREIA_TEST_PG")
HEAD = ScriptDirectory.from_config(alembic_config()).get_current_head()
D3_INDEXES = {  # added by the revision 0002, absent from a database of before Alembic
    "vision_resultat": "ix_vision_emplacement_ts",
    "alerte": "ix_alerte_id",
    "decision": "ix_decision_statut",
    "action": "ix_action_resultat",
    "etat_actionneur": "ix_etat_actionneur_zone_act_ts",
}
T0 = datetime(2026, 7, 15, 10, 0, tzinfo=UTC)


@pytest.fixture(
    params=[
        "sqlite",
        pytest.param(
            "postgresql",
            marks=pytest.mark.skipif(not PG, reason="SERREIA_TEST_PG non défini"),
        ),
    ]
)
def engine(request, tmp_path):
    if request.param == "sqlite":
        engine = make_engine(f"sqlite:///{tmp_path / 'serre.db'}")
    else:
        engine = make_engine(PG)
        drop_db(engine)
    yield engine
    if request.param == "postgresql":
        drop_db(engine)
    engine.dispose()


def migrate(engine, fn, target):
    with engine.connect() as conn:  # Alembic commits each revision (env.py)
        fn(alembic_config(conn), target)


def differences(engine) -> list:
    with engine.connect() as conn:
        ctx = MigrationContext.configure(conn, opts={"include_object": include_object})
        return compare_metadata(ctx, m.Base.metadata)


def version(engine) -> str | None:
    with engine.connect() as conn:
        return MigrationContext.configure(conn).get_current_revision()


def model_tables(engine) -> set[str]:
    return set(inspect(engine).get_table_names()) & set(m.Base.metadata.tables)


def hypertables(engine) -> set[str]:
    with engine.connect() as conn:
        sql = "SELECT hypertable_name FROM timescaledb_information.hypertables"
        return set(conn.exec_driver_sql(sql).scalars())


def test_upgrade_head_gives_the_schema_of_the_models(engine):
    init_db(engine)
    assert version(engine) == HEAD
    assert differences(engine) == []
    if engine.dialect.name == "postgresql":
        assert {"mesure", "vision_resultat", "etat_actionneur", "alerte"} <= hypertables(engine)
    init_db(engine)  # up to date: no-op
    assert version(engine) == HEAD


def test_downgrade_base_then_upgrade_head(engine):
    init_db(engine)
    migrate(engine, command.downgrade, "base")
    assert version(engine) is None
    assert model_tables(engine) == set()
    migrate(engine, command.upgrade, "head")
    assert version(engine) == HEAD
    assert differences(engine) == []


def test_d3_indexes(engine):
    init_db(engine)
    insp = inspect(engine)
    for table, name in D3_INDEXES.items():
        assert name in {i["name"] for i in insp.get_indexes(table)}, name
    statut = next(i for i in insp.get_indexes("decision") if i["name"] == "ix_decision_statut")
    if engine.dialect.name == "postgresql":  # partial on PostgreSQL only
        assert "proposee" in statut["dialect_options"]["postgresql_where"]


def test_init_db_adopts_a_database_created_before_alembic(engine):
    """Database of the former `init_db` (`create_all`) with an older model: no
    `alembic_version`, a table and a nullable column missing, without the D3 indexes."""
    tables = [t for t in m.Base.metadata.sorted_tables if t.name != "agent_proposition"]
    m.Base.metadata.create_all(engine, tables=tables)
    with engine.begin() as conn:
        for name in D3_INDEXES.values():
            conn.exec_driver_sql(f"DROP INDEX {name}")
        conn.exec_driver_sql("ALTER TABLE zone DROP COLUMN disposition")
        conn.execute(m.Serre.__table__.insert().values(id="maison", nom="Maison"))
        conn.execute(m.Zone.__table__.insert().values(id="z1", serre_id="maison", nom="Nord"))
        conn.execute(
            m.Mesure.__table__.insert().values(
                ts=T0, capteur_id="c1", zone="z1", type="temperature", noeud="esp32-01",
                valeur=21.5, unite="°C", qualite="ok",
            )
        )  # fmt: skip
    assert version(engine) is None

    init_db(engine)

    assert version(engine) == HEAD
    assert differences(engine) == []
    assert "disposition" in {c["name"] for c in inspect(engine).get_columns("zone")}
    with engine.connect() as conn:
        assert conn.execute(m.Zone.__table__.select()).one().nom == "Nord"
        assert conn.execute(m.Mesure.__table__.select()).one().valeur == 21.5
    if engine.dialect.name == "postgresql":
        assert {"mesure", "alerte"} <= hypertables(engine)


def test_0006_request_id_of_the_agent_down_and_up(engine):
    """Revision 0006 (docs/18 A5): nullable `agent_journal.request_id`, rows kept."""
    init_db(engine)
    row = dict(conversation_id="c1", ts=T0, type="assistant", contenu={}, tokens_entree=0,
               tokens_sortie=0, tokens_cache_lus=0, tokens_cache_ecrits=0)  # fmt: skip

    def columns() -> set[str]:
        return {c["name"] for c in inspect(engine).get_columns("agent_journal")}

    with engine.begin() as conn:
        conn.execute(m.AgentJournal.__table__.insert().values(**row, request_id="req_1"))
    migrate(engine, command.downgrade, "0005")
    assert version(engine) == "0005" and "request_id" not in columns()
    migrate(engine, command.upgrade, "0006")
    assert "request_id" in columns()
    with engine.begin() as conn:
        conn.execute(m.AgentJournal.__table__.insert().values(**row))
        rows = conn.execute(m.AgentJournal.__table__.select().order_by("id")).all()
    assert [(r.conversation_id, r.request_id) for r in rows] == [("c1", None), ("c1", None)]


def test_0007_harvests_down_and_up(engine):
    """Revision 0007 (docs/22 L15): table `recolte`, and nothing else."""
    init_db(engine)
    others = model_tables(engine) - {"recolte", "humectation", "pesee", "push_abonnement"}  # later
    migrate(engine, command.downgrade, "0006")
    assert version(engine) == "0006" and model_tables(engine) == others
    migrate(engine, command.upgrade, "0007")
    assert model_tables(engine) == others | {"recolte"}


def test_0008_leaf_wetness_down_and_up(engine):
    """Revision 0008 (docs/22 L6): table `humectation`, and nothing else."""
    init_db(engine)
    others = model_tables(engine) - {"humectation", "pesee", "push_abonnement"}
    migrate(engine, command.downgrade, "0007")
    assert version(engine) == "0007" and model_tables(engine) == others
    migrate(engine, command.upgrade, "0008")
    assert model_tables(engine) == others | {"humectation"}


def test_0009_weighings_down_and_up(engine):
    """Revision 0009 (docs/22 L10): table `pesee`, and nothing else."""
    init_db(engine)
    others = model_tables(engine) - {"pesee", "push_abonnement"}
    migrate(engine, command.downgrade, "0008")
    assert version(engine) == "0008" and model_tables(engine) == others
    migrate(engine, command.upgrade, "0009")
    assert model_tables(engine) == others | {"pesee"}


def test_0010_humectation_source_down_and_up(engine):
    """Revision 0010 (docs/22 L6): `humectation.source` and `conversation_id`; the rows
    typed before it count as typed by the user."""
    init_db(engine)
    migrate(engine, command.downgrade, "0009")
    cols = {c["name"] for c in inspect(engine).get_columns("humectation")}
    assert version(engine) == "0009" and not cols & {"source", "conversation_id"}
    with engine.begin() as c:
        c.execute(
            text(
                "INSERT INTO humectation (zone, etat, ts, saisie) VALUES "
                "('z1', 'seche', '2026-12-01 08:00:00', '2026-12-01 08:00:00')"
            )
        )
    migrate(engine, command.upgrade, "0010")
    with engine.begin() as c:
        assert c.execute(text("SELECT source, conversation_id FROM humectation")).one() == (
            "utilisateur",
            None,
        )


def test_0011_push_subscriptions_down_and_up(engine):
    """Revision 0011 (docs/18 U6): table `push_abonnement`, endpoint unique, and nothing else."""
    init_db(engine)
    others = model_tables(engine) - {"push_abonnement"}
    migrate(engine, command.downgrade, "0010")
    assert version(engine) == "0010" and model_tables(engine) == others
    migrate(engine, command.upgrade, "0011")
    assert model_tables(engine) == others | {"push_abonnement"}
    index = next(
        i
        for i in inspect(engine).get_indexes("push_abonnement")
        if i["name"] == "uq_push_abonnement_endpoint"
    )
    assert index["unique"] and index["column_names"] == ["endpoint"]
    assert differences(engine) == []
