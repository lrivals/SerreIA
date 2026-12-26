"""Helpers of the backend tests: an in-memory database seeded with serre.yaml."""

import time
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


DEADLOCK_TRIES = 5


def _delete_jobs(engine) -> None:
    """Delete the TimescaleDB policy jobs (ids >= 1000), the background workers stopped.

    A job started by the scheduler (they run as soon as they are created) deadlocks with
    `delete_job` and with `DROP TABLE`: `delete_job` takes the job's advisory lock while
    holding catalog locks the running job waits for (CI of main, 25/12/2026, job 1038). So:
    the workers of this database are stopped first (their running jobs end with them), each
    job is deleted in its own transaction, and only a deadlock is retried, a bounded number
    of times; any other error is raised. The workers are started again by `drop_db`.
    """
    from psycopg.errors import DeadlockDetected
    from sqlalchemy.exc import OperationalError

    with engine.begin() as conn:
        conn.exec_driver_sql("SELECT _timescaledb_functions.stop_background_workers()")
    with engine.connect() as conn:
        ids = (
            conn.exec_driver_sql(
                "SELECT job_id FROM timescaledb_information.jobs WHERE job_id >= 1000"
            )
            .scalars()
            .all()
        )
    for job_id in ids:
        for attempt in range(DEADLOCK_TRIES):
            try:
                with engine.begin() as conn:
                    conn.exec_driver_sql(f"SELECT delete_job({int(job_id)})")
                break
            except OperationalError as e:
                if not isinstance(e.orig, DeadlockDetected) or attempt == DEADLOCK_TRIES - 1:
                    raise
                time.sleep(0.2 * (attempt + 1))


def drop_db(engine) -> None:
    """Empty a test database (PostgreSQL of `SERREIA_TEST_PG`): the tables of the models and
    the Alembic version, so that the next `init_db` starts from scratch. On TimescaleDB, the
    policy jobs first, workers stopped (`_delete_jobs`); then the continuous aggregates of
    `mesure` (revision 0003), which depend on it; the workers are started again at the end."""
    timescale = False
    if engine.dialect.name == "postgresql":
        with engine.connect() as conn:
            ext = "SELECT 1 FROM pg_extension WHERE extname = 'timescaledb'"
            timescale = bool(conn.exec_driver_sql(ext).scalar())
        if timescale:
            _delete_jobs(engine)
        with engine.begin() as conn:
            for view in ("mesure_1j", "mesure_1h"):
                conn.exec_driver_sql(f"DROP MATERIALIZED VIEW IF EXISTS {view}")
    Base.metadata.drop_all(engine)
    with engine.begin() as conn:
        conn.exec_driver_sql("DROP TABLE IF EXISTS alembic_version")
        if timescale:
            conn.exec_driver_sql("SELECT _timescaledb_functions.start_background_workers()")
