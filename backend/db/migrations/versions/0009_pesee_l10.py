"""Weighed pots (docs/22 L10): `pesee(id, emplacement, sec, masse_kg, sonde, ts)`, base of the
calibration of the soil probes (`eau_sol`). Created only if absent: a database adopted by
`init_db` may have been created from the current models.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | Sequence[str] | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if "pesee" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "pesee",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("emplacement", sa.String(length=32), nullable=False),
        sa.Column("sec", sa.Boolean(), nullable=False),
        sa.Column("masse_kg", sa.Float(), nullable=False),
        sa.Column("sonde", sa.Float(), nullable=True),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_pesee_emplacement_ts", "pesee", ["emplacement", "ts"])


def downgrade() -> None:
    op.drop_table("pesee")
