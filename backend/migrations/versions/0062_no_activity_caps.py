"""No limits on the number of operations or on the agents' activity (owner decision of
03/12/2026): the per-portfolio wake caps of intraday mode A (`intraday_max_wakes_per_hour`,
from 0046, and `intraday_max_wakes_day`, from 0055, with their check constraints) go away,
and the automatic rules' trade-count brakes (`max_trades_hour`, `max_trades_day`) leave the
portfolios' `auto_brakes` (the rule versions keep them as history; they are ignored).

Downgrade: the wake columns are back with their old defaults (6 per hour, no daily cap);
the brake keys are not restored (missing keys take the defaults of the older code).

Revision ID: 0062
"""
import sqlalchemy as sa
from alembic import op

revision = "0062"
down_revision = "0061"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("ck_portfolios_intraday_max_wakes_day", "portfolios", type_="check")
    op.drop_constraint("ck_portfolios_intraday_max_wakes_per_hour", "portfolios", type_="check")
    op.drop_column("portfolios", "intraday_max_wakes_day")
    op.drop_column("portfolios", "intraday_max_wakes_per_hour")
    op.execute("UPDATE portfolios SET auto_brakes = auto_brakes - 'max_trades_hour' - 'max_trades_day'")


def downgrade() -> None:
    op.add_column("portfolios", sa.Column(
        "intraday_max_wakes_per_hour", sa.Integer(), nullable=False, server_default=sa.text("6")))
    op.add_column("portfolios", sa.Column("intraday_max_wakes_day", sa.Integer(), nullable=True))
    op.create_check_constraint("ck_portfolios_intraday_max_wakes_per_hour", "portfolios",
                               "intraday_max_wakes_per_hour BETWEEN 1 AND 60")
    op.create_check_constraint(
        "ck_portfolios_intraday_max_wakes_day", "portfolios",
        "intraday_max_wakes_day IS NULL OR intraday_max_wakes_day BETWEEN 1 AND 500")
