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
    the Alembic version, so that the next `init_db` starts from scratch."""
    Base.metadata.drop_all(engine)
    with engine.begin() as conn:
        conn.exec_driver_sql("DROP TABLE IF EXISTS alembic_version")
