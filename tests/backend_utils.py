"""Helpers of the backend tests: an in-memory database seeded with serre.yaml."""

from datetime import UTC, datetime

from backend.db.models import Base
from backend.db.seed import seed
from backend.db.session import init_db, make_engine, make_sessions
from edge.controller.config import load_greenhouse

T0 = datetime(2026, 7, 15, 10, 0, tzinfo=UTC)  # 12:00 Europe/Paris


def seeded_db(url: str = "sqlite://", now: datetime = T0):
    engine = make_engine(url)
    init_db(engine)
    sessions = make_sessions(engine)
    with sessions.begin() as s:
        seed(s, load_greenhouse(), now)
    return engine, sessions


def drop_db(engine) -> None:
    """Empty a test database (PostgreSQL of `SERREIA_TEST_PG`): the tables of the models and
    the Alembic version, so that the next `init_db` starts from scratch. On TimescaleDB, the
    policy jobs first, alone in their transaction: a job started by the scheduler (they run
    as soon as they are created) would otherwise deadlock with `DROP TABLE` (the drop holds
    locks the job waits for, and waits for the job's advisory lock). Then the continuous
    aggregates of `mesure` (revision 0003): they depend on it."""
    if engine.dialect.name == "postgresql":
        with engine.begin() as conn:
            ext = "SELECT 1 FROM pg_extension WHERE extname = 'timescaledb'"
            if conn.exec_driver_sql(ext).scalar():
                conn.exec_driver_sql(
                    "SELECT delete_job(job_id) FROM timescaledb_information.jobs "
                    "WHERE job_id >= 1000"
                )
        with engine.begin() as conn:
            for view in ("mesure_1j", "mesure_1h"):
                conn.exec_driver_sql(f"DROP MATERIALIZED VIEW IF EXISTS {view}")
    Base.metadata.drop_all(engine)
    with engine.begin() as conn:
        conn.exec_driver_sql("DROP TABLE IF EXISTS alembic_version")
