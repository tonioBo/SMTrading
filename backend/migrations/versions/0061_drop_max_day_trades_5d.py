"""No cap on day trades (owner decision of 03/12/2026): the per-portfolio cap
`portfolios.max_day_trades_5d` (and its check constraint, from 0046) goes away. It mirrored the US
pattern-day-trader rule, retired by FINRA on 04/06/2026; the day trades stay counted as information.

Downgrade: the nullable column (no cap) and its constraint are back; the old values are lost.

Revision ID: 0061
"""
import sqlalchemy as sa
from alembic import op

revision = "0061"
down_revision = "0060"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("ck_portfolios_max_day_trades_5d", "portfolios", type_="check")
    op.drop_column("portfolios", "max_day_trades_5d")


def downgrade() -> None:
    op.add_column("portfolios", sa.Column("max_day_trades_5d", sa.Integer(), nullable=True))
    op.create_check_constraint("ck_portfolios_max_day_trades_5d", "portfolios",
                               "max_day_trades_5d IS NULL OR max_day_trades_5d >= 0")
