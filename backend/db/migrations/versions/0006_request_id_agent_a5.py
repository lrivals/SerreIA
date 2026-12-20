"""Identifier of the Claude API request in the log of the agent (docs/18 A5).

`agent_journal.request_id` (nullable): the `request-id` of the API response (`req_…`) for the
`assistant` and `compaction` entries, and for an `erreur` when the API answered with an
error; null otherwise (messages, tool calls, fake LLM of the tests). Added only if absent: a
database adopted by `init_db` may have been created from the current models.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-20
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | Sequence[str] | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    columns = sa.inspect(op.get_bind()).get_columns("agent_journal")
    if "request_id" not in {c["name"] for c in columns}:
        op.add_column("agent_journal", sa.Column("request_id", sa.String(128), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("agent_journal") as batch:  # SQLite: table rebuilt
        batch.drop_column("request_id")
