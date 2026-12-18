"""Missing indexes (docs/18 D3).

- `vision_resultat (emplacement_id, ts)`: latest results of an emplacement;
- `alerte (id)`: the primary key is (ts, id), it does not serve a lookup by id alone
  (acknowledgement, `api/alertes.py`);
- `decision (statut)`: pending proposals; partial (`statut = 'proposee'`) on PostgreSQL,
  plain on SQLite;
- `action (resultat)`;
- `etat_actionneur (zone, actionneur, ts)`: latest state of an actuator.

No `ts DESC`: a B-tree is read backwards as fast for `ORDER BY ts DESC`, and SQLite cannot
reflect an expression index, so autogenerate would no longer compare these ones.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-18
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PROPOSEE = sa.text("statut = 'proposee'")
INDEXES = [
    ("ix_vision_emplacement_ts", "vision_resultat", ["emplacement_id", "ts"], {}),
    ("ix_alerte_id", "alerte", ["id"], {}),
    ("ix_decision_statut", "decision", ["statut"], {"postgresql_where": PROPOSEE}),
    ("ix_action_resultat", "action", ["resultat"], {}),
    ("ix_etat_actionneur_zone_act_ts", "etat_actionneur", ["zone", "actionneur", "ts"], {}),
]


def upgrade() -> None:
    for name, table, columns, kw in INDEXES:
        op.create_index(name, table, columns, **kw)


def downgrade() -> None:
    for name, table, _, _ in reversed(INDEXES):
        op.drop_index(name, table_name=table)
