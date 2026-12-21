"""Harvests typed by the user (docs/22 L15): `recolte(id, jour, plante_id, zone,
emplacement_id, masse_g, notes, ts)`, base of the indicators per kg of the consumption.
Created only if absent: a database adopted by `init_db` may have been created from the
current models.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | Sequence[str] | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if "recolte" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "recolte",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("jour", sa.Date(), nullable=False),
        sa.Column("plante_id", sa.String(length=64), nullable=False),
        sa.Column("zone", sa.String(length=16), nullable=False),
        sa.Column("emplacement_id", sa.String(length=32), nullable=False),
        sa.Column("masse_g", sa.Float(), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["plante_id"], ["plante.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_recolte_jour", "recolte", ["jour"])
    op.create_index("ix_recolte_plante_id", "recolte", ["plante_id"])


def downgrade() -> None:
    op.drop_table("recolte")
