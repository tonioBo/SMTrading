"""Nightly snapshot for the Laboratorio (owner decision of 08/12/2026, spec 2026-12-08-lab-universo-storico-design.md):
`fundamentals_snapshots` (fundamentals of US and European stocks, Finnhub or Yahoo, one row per day and symbol, with the time
read), `sestante_snapshots` (Sestante's answers for the 300 of the month, with the time of the answer) and
`lab_snapshot_sets` (the fixed 300 of each month).

Downgrade: the three tables dropped (their history with them).

Revision ID: 0068
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0068"
down_revision = "0067"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "fundamentals_snapshots",
        sa.Column("day", sa.Date(), primary_key=True),
        sa.Column("symbol", sa.String(64), primary_key=True),
        sa.Column("provider", sa.String(16), nullable=False),
        sa.Column("collected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("market_cap", sa.Numeric(), nullable=True),
        sa.Column("pe", sa.Numeric(), nullable=True),
        sa.Column("eps", sa.Numeric(), nullable=True),
        sa.Column("dividend_yield", sa.Numeric(), nullable=True),
        sa.Column("high_52w", sa.Numeric(), nullable=True),
        sa.Column("low_52w", sa.Numeric(), nullable=True),
        sa.Column("currency", sa.String(16), nullable=True),
        sa.Column("extra", postgresql.JSONB(), nullable=True),
    )
    op.create_index("ix_fundamentals_snapshots_symbol_day", "fundamentals_snapshots", ["symbol", "day"])
    op.create_table(
        "sestante_snapshots",
        sa.Column("day", sa.Date(), primary_key=True),
        sa.Column("symbol", sa.String(64), primary_key=True),
        sa.Column("tool", sa.String(16), primary_key=True),
        sa.Column("asked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("answered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(8), nullable=False),
        sa.Column("message", sa.Text(), nullable=True),
        sa.Column("answer", postgresql.JSONB(), nullable=True),
        sa.CheckConstraint("status in ('ok', 'errore')", name="ck_sestante_snapshots_status"),
    )
    op.create_index("ix_sestante_snapshots_symbol_day", "sestante_snapshots", ["symbol", "day"])
    op.create_table(
        "lab_snapshot_sets",
        sa.Column("month", sa.String(7), primary_key=True),
        sa.Column("symbol", sa.String(64), primary_key=True),
        sa.Column("rank", sa.Integer(), nullable=False),
        sa.Column("dollar_volume", sa.Numeric(), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("lab_snapshot_sets")
    op.drop_index("ix_sestante_snapshots_symbol_day", table_name="sestante_snapshots")
    op.drop_table("sestante_snapshots")
    op.drop_index("ix_fundamentals_snapshots_symbol_day", table_name="fundamentals_snapshots")
    op.drop_table("fundamentals_snapshots")
