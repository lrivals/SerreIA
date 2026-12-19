"""Engine, schema migrations (Alembic) and dialect helpers.

The URL comes from `--db` or the `SERREIA_DB` environment variable; default: the
PostgreSQL + TimescaleDB of `backend/docker-compose.yml`. SQLite works too (tests, demo
without Docker): same tables, without hypertables.
"""

import os
from datetime import UTC, datetime
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, Engine, Table, and_, create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

DEFAULT_URL = "postgresql+psycopg://serreia:serreia@localhost:5432/serreia"
MIGRATIONS = Path(__file__).with_name("migrations")


def db_url(url: str | None = None) -> str:
    return url or os.environ.get("SERREIA_DB", DEFAULT_URL)


def make_engine(url: str | None = None) -> Engine:
    url = db_url(url)
    if url in ("sqlite://", "sqlite:///:memory:"):  # one shared in-memory database
        return create_engine(url, poolclass=StaticPool, connect_args={"check_same_thread": False})
    if url.startswith("sqlite"):
        return create_engine(url, connect_args={"check_same_thread": False})
    return create_engine(url, pool_pre_ping=True)


def init_db(engine: Engine) -> None:
    """Bring the schema to the last Alembic revision (`backend/db/migrations`), hypertables
    included on PostgreSQL. Run at every start: a no-op when the database is up to date.

    A database created before Alembic (tables but no `alembic_version`) goes through the
    same path: the initial revision only creates what it lacks (tables, nullable columns,
    indexes, hypertables) and keeps the data, then the next revisions apply. The connection
    is not in a transaction: Alembic opens one per revision (see `env.py`)."""
    with engine.connect() as conn:
        command.upgrade(alembic_config(conn), "head")


def alembic_config(conn: Connection | None = None) -> Config:
    """Alembic configuration without `alembic.ini`, on an open connection (see `env.py`)."""
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS))
    cfg.attributes["connection"] = conn
    return cfg


def include_object(obj, name, type_, reflected, compare_to) -> bool:
    """Autogenerate filter: ignore the `<table>_ts_idx` index that TimescaleDB creates on
    each hypertable (`ts DESC`), absent from the models."""
    return not (
        type_ == "index" and reflected and compare_to is None and name == f"{obj.table.name}_ts_idx"
    )


def make_sessions(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(engine, expire_on_commit=False)


def insert(session: Session, table: Table):
    """Dialect `INSERT` supporting `on_conflict_do_nothing` / `on_conflict_do_update`."""
    if session.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as dialect_insert
    else:
        from sqlalchemy.dialects.sqlite import insert as dialect_insert
    return dialect_insert(table)


def latest(session: Session, model, keys: list, *where, tiebreak: tuple = ()) -> list:
    """Latest row (greatest `ts`) of `model` per group of `keys` among the rows matching
    `where`, in one query (docs/18 A6): `DISTINCT ON` on PostgreSQL, elsewhere a join on the
    `max(ts)` of each group (NULL keys matched with `IS`). Rows sharing the latest `ts` of a
    group: the first in the `tiebreak` order. Order of the result: unspecified."""
    if session.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import distinct_on

        q = select(model).where(*where).ext(distinct_on(*keys))
        return list(session.scalars(q.order_by(*keys, model.ts.desc(), *tiebreak)))
    top = select(*keys, func.max(model.ts).label("ts_max")).where(*where).group_by(*keys)
    top = top.subquery()
    on = and_(model.ts == top.c.ts_max, *(k.is_not_distinct_from(top.c[k.key]) for k in keys))
    rows, seen = [], set()
    for r in session.scalars(select(model).join(top, on).where(*where).order_by(*tiebreak)):
        group = tuple(getattr(r, k.key) for k in keys)
        if group not in seen:
            seen.add(group)
            rows.append(r)
    return rows


def utc(ts: datetime) -> datetime:
    """Aware UTC datetime; SQLite gives back naive datetimes, stored in UTC."""
    return ts.replace(tzinfo=UTC) if ts.tzinfo is None else ts.astimezone(UTC)
