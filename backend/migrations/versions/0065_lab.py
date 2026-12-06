"""The Laboratorio (owner decision of 05/12/2026): strategies written in Python by the Sperimentatore
(`lab_strategies`, one row per frozen code, ref LAB-n), their nightly signals (`lab_signals`) and how each night went
(`lab_nights`); `portfolios.lab` marks the Laboratorio portfolio (never linked to a broker, only lab strategies).

Downgrade: the three tables, the sequence and the column dropped.

Revision ID: 0065
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0065"
down_revision = "0064"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE SEQUENCE lab_strategy_seq")
    op.create_table(
        "lab_strategies",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("ref", sa.String(16), nullable=False, unique=True),
        sa.Column("agent_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("agents.id", ondelete="SET NULL"),
                  nullable=True),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("sha256", sa.CHAR(64), nullable=False, unique=True),
        sa.Column("declaration", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("holdout_backtest_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("backtests.id", ondelete="SET NULL"), nullable=True),
        sa.Column("last_backtest_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("backtests.id", ondelete="SET NULL"), nullable=True),
    )
    op.create_table(
        "lab_signals",
        sa.Column("ref", sa.String(16), primary_key=True),
        sa.Column("day", sa.Date(), primary_key=True),
        sa.Column("symbol", sa.String(64), primary_key=True),
        sa.Column("signal", sa.String(8), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "lab_nights",
        sa.Column("ref", sa.String(16), primary_key=True),
        sa.Column("day", sa.Date(), primary_key=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.add_column("portfolios", sa.Column("lab", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_column("portfolios", "lab")
    op.drop_table("lab_nights")
    op.drop_table("lab_signals")
    op.drop_table("lab_strategies")
    op.execute("DROP SEQUENCE lab_strategy_seq")
