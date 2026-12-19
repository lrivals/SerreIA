"""Summary of the compacted history of a conversation with the agent (docs/18 G2).

`agent_conversation.resume` (JSON, nullable): the summary of the oldest turns, written by
the model when the conversation passes the compaction threshold, with the identifiers
cited in them (`backend/agent/compaction.py`). Null until a first compaction. Added only
if absent: a database adopted by `init_db` may have been created from the current models.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | Sequence[str] | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    columns = sa.inspect(op.get_bind()).get_columns("agent_conversation")
    if "resume" not in {c["name"] for c in columns}:
        op.add_column("agent_conversation", sa.Column("resume", JSON, nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("agent_conversation") as batch:  # SQLite: table rebuilt
        batch.drop_column("resume")
