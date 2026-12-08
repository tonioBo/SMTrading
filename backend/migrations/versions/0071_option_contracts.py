"""Options (spec 2026-12-08-opzioni-design.md §3, §6): `option_contracts` (the contract data of
an option instrument, from Alpaca) and `option_events` (closed before expiry, expired,
exercised, assigned, settled at intrinsic value; simulated or from the broker).

Downgrade: both tables dropped (the option instruments stay in `instruments`).

Revision ID: 0071
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0071"
down_revision = "0070"
branch_labels = None
depends_on = None

NUM = sa.Numeric(38, 18)


def upgrade() -> None:
    op.create_table(
        "option_contracts",
        sa.Column("symbol", sa.String(64), sa.ForeignKey("instruments.symbol"), primary_key=True),
        sa.Column("underlying", sa.String(64), sa.ForeignKey("instruments.symbol"),
                  nullable=False),
        sa.Column("root", sa.String(8), nullable=False),
        sa.Column("expiry", sa.Date(), nullable=False),
        sa.Column("strike", NUM, nullable=False),
        sa.Column("right", sa.String(4), nullable=False),
        sa.Column("style", sa.String(8), nullable=False),
        sa.Column("multiplier", sa.Integer(), nullable=False),
        sa.Column("standard", sa.Boolean(), nullable=False),
        sa.Column("penny", sa.Boolean(), nullable=False),
        sa.Column("broker_id", sa.String(64), nullable=True),
        sa.Column("open_interest", sa.Integer(), nullable=True),
        sa.Column("oi_date", sa.Date(), nullable=True),
        sa.Column("tradable", sa.Boolean(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.CheckConstraint("\"right\" in ('call','put')", name="ck_option_contracts_right"),
    )
    op.create_index("ix_option_contracts_underlying_expiry", "option_contracts",
                    ["underlying", "expiry"])
    op.create_table(
        "option_events",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("portfolio_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("portfolios.id"), nullable=False),
        sa.Column("symbol", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("contracts", sa.Integer(), nullable=False),
        sa.Column("strike", NUM, nullable=False),
        sa.Column("underlying_price", NUM, nullable=True),
        sa.Column("source", sa.String(8), nullable=False, server_default=sa.text("'sim'")),
        sa.Column("broker_activity_id", sa.String(128), nullable=True, unique=True),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.Column("note", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "kind in ('close_before','expire','exercise','assign','cash_settle')",
            name="ck_option_events_kind"),
        sa.CheckConstraint("source in ('sim','broker')", name="ck_option_events_source"),
    )
    op.create_index("ix_option_events_portfolio_at", "option_events", ["portfolio_id", "at"])


def downgrade() -> None:
    op.drop_index("ix_option_events_portfolio_at", table_name="option_events")
    op.drop_table("option_events")
    op.drop_index("ix_option_contracts_underlying_expiry", table_name="option_contracts")
    op.drop_table("option_contracts")
