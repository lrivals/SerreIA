"""Alembic environment of the server database (docs/09 §7).

Two entry points: `backend.db.session.init_db`, which passes its open connection in
`config.attributes["connection"]`, and the command line (`alembic -c alembic.ini …`), whose
URL comes from `-x db=<url>`, else from the same source as the application
(`backend.db.session.db_url`: `SERREIA_DB`, else the PostgreSQL of docker-compose).
`render_as_batch` lets the revisions alter SQLite tables (copy and move). One transaction per
revision, on a connection outside any transaction: a revision may need an autocommit block
(continuous aggregates of 0003, docs/18 D2).
"""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import Connection

from backend.db.models import Base
from backend.db.session import db_url, include_object, make_engine

config = context.config
if config.config_file_name is not None and config.attributes.get("connection") is None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def run(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        render_as_batch=True,
        compare_type=True,
        include_object=include_object,
        transaction_per_migration=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def main() -> None:
    connection = config.attributes.get("connection")
    if connection is not None:
        run(connection)
        return
    engine = make_engine(db_url(context.get_x_argument(as_dictionary=True).get("db")))
    with engine.connect() as connection:
        run(connection)
    engine.dispose()


if context.is_offline_mode():
    raise SystemExit("offline mode (--sql) is not supported: run against a database")
main()
