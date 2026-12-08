"""Options (spec 2026-12-08-opzioni-design.md §1, §8), all off: the risk profile's switch
and limits (`risk_profiles.options_*`), the portfolio's switch (`portfolios.options_enabled`)
and the system switch `app_settings["options"]` (inserted if missing, off).

Downgrade: the columns dropped, the system switch row deleted.

Revision ID: 0070
"""
import sqlalchemy as sa
from alembic import op

revision = "0070"
down_revision = "0069"
branch_labels = None
depends_on = None

PROFILE_COLUMNS = (
    ("options_enabled", sa.Boolean(), "false"),
    ("options_max_premium_trade_eur", sa.Numeric(38, 18), "200"),
    ("options_max_pct", sa.Numeric(38, 18), "5"),
    ("options_max_contracts_order", sa.Integer(), "5"),
    ("options_min_dte", sa.Integer(), "7"),
    ("options_max_dte", sa.Integer(), "120"),
    ("options_max_spread_pct", sa.Numeric(38, 18), "15"),
    ("options_close_days_before", sa.Integer(), "1"),
    ("options_short_covered", sa.Boolean(), "false"),
)


def upgrade() -> None:
    for name, type_, default in PROFILE_COLUMNS:
        op.add_column("risk_profiles", sa.Column(name, type_, nullable=False,
                                                 server_default=sa.text(default)))
    op.add_column("portfolios", sa.Column("options_enabled", sa.Boolean(), nullable=False,
                                          server_default=sa.false()))
    op.execute(
        "insert into app_settings (key, value) values "
        "('options', '{\"on\": false, \"live_on\": false, \"short_covered_on\": false}'::jsonb) "
        "on conflict (key) do nothing")


def downgrade() -> None:
    op.execute("delete from app_settings where key = 'options'")
    op.drop_column("portfolios", "options_enabled")
    for name, _type, _default in reversed(PROFILE_COLUMNS):
        op.drop_column("risk_profiles", name)
