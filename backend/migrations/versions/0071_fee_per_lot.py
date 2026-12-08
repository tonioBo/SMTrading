"""Fee per lot (spec 2026-12-08-opzioni-design.md §9): `fee_rules.per_lot`, an amount per
lot of the instrument (per contract for an option), 0 on every existing rule.

Downgrade: the column dropped.

Revision ID: 0071
"""
import sqlalchemy as sa
from alembic import op

revision = "0071"
down_revision = "0070"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("fee_rules", sa.Column("per_lot", sa.Numeric(38, 18), nullable=False,
                                         server_default=sa.text("0")))


def downgrade() -> None:
    op.drop_column("fee_rules", "per_lot")
