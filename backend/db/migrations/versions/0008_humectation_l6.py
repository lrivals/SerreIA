"""Leaf wetness observations (docs/22 L6): `humectation(id, zone, etat, ts, notes, saisie)`,
base of the calibration of `risque.hr_humectation`. Created only if absent: a database
adopted by `init_db` may have been created from the current models.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | Sequence[str] | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if "humectation" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "humectation",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("zone", sa.String(length=16), nullable=False),
        sa.Column("etat", sa.String(length=8), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("saisie", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_humectation_zone_ts", "humectation", ["zone", "ts"])


def downgrade() -> None:
    op.drop_table("humectation")
