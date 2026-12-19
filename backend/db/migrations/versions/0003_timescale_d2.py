"""Retention, compression and continuous aggregates of `mesure` (docs/18 D2).

On PostgreSQL + TimescaleDB only (no-op on SQLite):
- compression of the chunks older than 7 days, segmented by series (`zone, type,
  capteur_id`: a segment is the series of one sensor), ordered by `ts DESC`;
- retention: raw chunks older than 1 year are dropped;
- continuous aggregates `mesure_1h` and `mesure_1j` (`backend/series.py` reads them past a
  48 h window): per bucket and series key (`zone, type, emplacement`), `n`, `somme`,
  `moyenne`, `min`, `max`, `unite`, errors excluded like the API. `somme` and `n` give the
  exact mean of a wider bucket. Real time (`materialized_only = false`): the buckets not
  yet materialized are computed from the raw table. Their refresh window stays well inside
  the retention, so the aggregates outlive the raw data they come from.

A continuous aggregate cannot be refreshed inside a transaction (nor created `WITH DATA`):
created `WITH NO DATA`, then refreshed once, in an Alembic autocommit block, so that a
database with history gets its aggregates at once. The block commits what precedes it;
`env.py` runs one transaction per revision.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-18
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COMPRESS_AFTER = "7 days"
RETENTION = "1 year"
# name: (bucket, refresh start_offset, end_offset, schedule_interval)
AGGREGATES = {
    "mesure_1h": ("1 hour", "3 days", "1 hour", "30 minutes"),
    "mesure_1j": ("1 day", "7 days", "1 day", "6 hours"),
}


def timescale(conn: sa.Connection) -> bool:
    if conn.dialect.name != "postgresql":
        return False
    sql = "SELECT 1 FROM pg_extension WHERE extname = 'timescaledb'"
    return bool(conn.exec_driver_sql(sql).scalar())


def aggregate_sql(name: str, bucket: str) -> str:
    return f"""
        CREATE MATERIALIZED VIEW IF NOT EXISTS {name}
        WITH (timescaledb.continuous, timescaledb.materialized_only = false) AS
        SELECT time_bucket(INTERVAL '{bucket}', ts) AS bucket, zone, type, emplacement,
               count(*) AS n, sum(valeur) AS somme, avg(valeur) AS moyenne,
               min(valeur) AS min, max(valeur) AS max, min(unite) AS unite
        FROM mesure
        WHERE qualite <> 'erreur'
        GROUP BY bucket, zone, type, emplacement
        WITH NO DATA"""


def upgrade() -> None:
    if not timescale(op.get_bind()):
        return
    op.execute(
        "ALTER TABLE mesure SET (timescaledb.compress, "
        "timescaledb.compress_segmentby = 'zone, type, capteur_id', "
        "timescaledb.compress_orderby = 'ts DESC')"
    )
    op.execute(
        f"SELECT add_compression_policy('mesure', INTERVAL '{COMPRESS_AFTER}', "
        "if_not_exists => TRUE)"
    )
    op.execute(
        f"SELECT add_retention_policy('mesure', INTERVAL '{RETENTION}', if_not_exists => TRUE)"
    )
    with op.get_context().autocommit_block():
        for name, (bucket, start, end, every) in AGGREGATES.items():
            op.execute(aggregate_sql(name, bucket))
            op.execute(
                f"CREATE INDEX IF NOT EXISTS ix_{name}_zone_type_bucket "
                f"ON {name} (zone, type, bucket)"
            )
            op.execute(
                f"SELECT add_continuous_aggregate_policy('{name}', "
                f"start_offset => INTERVAL '{start}', end_offset => INTERVAL '{end}', "
                f"schedule_interval => INTERVAL '{every}', if_not_exists => TRUE)"
            )
            op.execute(f"CALL refresh_continuous_aggregate('{name}', NULL, NULL)")


def downgrade() -> None:
    if not timescale(op.get_bind()):
        return
    for name in reversed(AGGREGATES):
        op.execute(f"SELECT remove_continuous_aggregate_policy('{name}', if_exists => TRUE)")
        op.execute(f"DROP MATERIALIZED VIEW IF EXISTS {name}")
    op.execute("SELECT remove_retention_policy('mesure', if_exists => TRUE)")
    op.execute("SELECT remove_compression_policy('mesure', if_exists => TRUE)")
    # Compression can only be turned off once every chunk is decompressed.
    op.execute("SELECT decompress_chunk(c, if_compressed => TRUE) FROM show_chunks('mesure') c")
    op.execute("ALTER TABLE mesure SET (timescaledb.compress = false)")
