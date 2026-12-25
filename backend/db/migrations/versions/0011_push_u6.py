"""Web Push subscriptions of the critical alerts (docs/18 U6): `push_abonnement(id, endpoint
unique, p256dh, auth, utilisateur, creation, dernier_succes, echecs, derniere_erreur)`.
Created only if absent: a database adopted by `init_db` may have been created from the
current models.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-25
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | Sequence[str] | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if "push_abonnement" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "push_abonnement",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("endpoint", sa.String(length=1024), nullable=False),
        sa.Column("p256dh", sa.String(length=128), nullable=False),
        sa.Column("auth", sa.String(length=64), nullable=False),
        sa.Column("utilisateur", sa.String(length=64), nullable=True),
        sa.Column("creation", sa.DateTime(timezone=True), nullable=False),
        sa.Column("dernier_succes", sa.DateTime(timezone=True), nullable=True),
        sa.Column("echecs", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("derniere_erreur", sa.String(length=200), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("uq_push_abonnement_endpoint", "push_abonnement", ["endpoint"], unique=True)


def downgrade() -> None:
    op.drop_table("push_abonnement")
