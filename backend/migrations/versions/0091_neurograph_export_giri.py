"""The nightly export's fourth type, «giri» (E19, 16/12/2026), allowed in `neurograph_exports`:
`ck_neurograph_exports_kind` recreated with 'giri'. Without it the result of every «giri» send (already
received by Sestante) failed to be stored, so each night sent the file again and counted it failed (guasto
18/12 00:30).

Downgrade: the «giri» rows deleted, then the three-type constraint back. They are only the record of the
sends (Sestante keeps the files): after a new upgrade the next night sends them again and Sestante answers
«già presente».

Revision ID: 0091
Revises: 0090
"""
from alembic import op

revision = "0091"
down_revision = "0090"
branch_labels = None
depends_on = None

TABLE = "neurograph_exports"
NAME = "ck_neurograph_exports_kind"


def upgrade() -> None:
    op.drop_constraint(NAME, TABLE, type_="check")
    op.create_check_constraint(NAME, TABLE, "kind in ('decisioni', 'ordini', 'esecuzioni', 'giri')")


def downgrade() -> None:
    op.execute(f"DELETE FROM {TABLE} WHERE kind = 'giri'")
    op.drop_constraint(NAME, TABLE, type_="check")
    op.create_check_constraint(NAME, TABLE, "kind in ('decisioni', 'ordini', 'esecuzioni')")
