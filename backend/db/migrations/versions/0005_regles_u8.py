"""Rules editor (docs/18 U8): drafts and published versions of `regles.yaml` and of the
recipes, edited as YAML text in the UI.

`regles_brouillon(document, ts, contenu)`: the draft of each document; `regles_version
(document, version, ts, sha256, contenu, config_version)`: every published version, with
the `config_version` of the serre.yaml exported with it. Created only if absent: a
database adopted by `init_db` may have been created from the current models.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-20
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | Sequence[str] | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if "regles_brouillon" not in tables:
        op.create_table(
            "regles_brouillon",
            sa.Column("document", sa.String(length=16), nullable=False),
            sa.Column("ts", TS, nullable=False),
            sa.Column("contenu", sa.Text(), nullable=False),
            sa.PrimaryKeyConstraint("document"),
        )
    if "regles_version" not in tables:
        op.create_table(
            "regles_version",
            sa.Column("document", sa.String(length=16), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False),
            sa.Column("ts", TS, nullable=False),
            sa.Column("sha256", sa.String(length=64), nullable=False),
            sa.Column("contenu", sa.Text(), nullable=False),
            sa.Column("config_version", sa.Integer(), nullable=True),
            sa.PrimaryKeyConstraint("document", "version"),
        )


def downgrade() -> None:
    op.drop_table("regles_version")
    op.drop_table("regles_brouillon")
