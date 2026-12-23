"""Leaf wetness observations recorded by the agent (docs/22 L6): `humectation.source`
(`utilisateur` for the card of the dashboard and the rows before this revision, `agent` for
`noter_humectation`) and `humectation.conversation_id` (the chat it was told in). Added only
if absent: a database adopted by `init_db` may have been created from the current models.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | Sequence[str] | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("humectation")}
    if "source" not in columns:
        op.add_column(
            "humectation",
            sa.Column("source", sa.String(12), nullable=False, server_default="utilisateur"),
        )
    if "conversation_id" not in columns:
        op.add_column("humectation", sa.Column("conversation_id", sa.String(40), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("humectation") as batch:  # SQLite: table rebuilt
        batch.drop_column("conversation_id")
        batch.drop_column("source")
