"""Intraday mode A: `portfolios.intraday_max_wakes_day`, the most agent wakes (Paperclip
tasks) per Rome day for a portfolio; null = no daily cap (the hourly cap
`intraday_max_wakes_per_hour` still applies). Beyond it a signal is still recorded
(`intraday_triggers`, outcome `capped`) but no task is opened.

Downgrade: the column (and its check) is dropped.

Revision ID: 0055
"""
import sqlalchemy as sa
from alembic import op

revision = "0055"
down_revision = "0054"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("portfolios", sa.Column("intraday_max_wakes_day", sa.Integer, nullable=True))
    op.create_check_constraint(
        "ck_portfolios_intraday_max_wakes_day", "portfolios",
        "intraday_max_wakes_day IS NULL OR intraday_max_wakes_day BETWEEN 1 AND 500")


def downgrade() -> None:
    op.drop_constraint("ck_portfolios_intraday_max_wakes_day", "portfolios", type_="check")
    op.drop_column("portfolios", "intraday_max_wakes_day")
