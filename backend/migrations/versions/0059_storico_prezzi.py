"""«Storico dei prezzi nel database» (owner decision of 02/12/2026): the price history tables.

`price_ticks` and `bars_1m` split by month (ts), `bars_1d` by year (day), each with a default partition; the
partitions of the window the worker keeps ready are created here too (ticks: this month to +2; minute bars: 13 months
back to +2; daily bars: 2015 to next year), the worker adds the next ones. `price_coverage`, `price_backfill` and
`storico_sends` are plain tables.

Downgrade: every table dropped (the partitions with their parents).

Revision ID: 0059
"""
from datetime import UTC, date, datetime

import sqlalchemy as sa
from alembic import op

revision = "0059"
down_revision = "0058"
branch_labels = None
depends_on = None


def _add_months(d: date, n: int) -> date:
    m = d.year * 12 + d.month - 1 + n
    return date(m // 12, m % 12 + 1, 1)


def _month(table: str, first: date) -> str:
    nxt = _add_months(first, 1)
    return (f"CREATE TABLE IF NOT EXISTS {table}_y{first.year:04d}m{first.month:02d} PARTITION OF {table} "
            f"FOR VALUES FROM ('{first.isoformat()} 00:00:00+00') TO ('{nxt.isoformat()} 00:00:00+00')")


def upgrade() -> None:
    op.execute("""
        CREATE TABLE price_ticks (
            symbol VARCHAR(32) NOT NULL,
            ts TIMESTAMP WITH TIME ZONE NOT NULL,
            bid NUMERIC, ask NUMERIC, last NUMERIC, volume NUMERIC,
            provider VARCHAR(32) NOT NULL,
            CONSTRAINT pk_price_ticks PRIMARY KEY (symbol, ts)
        ) PARTITION BY RANGE (ts)""")
    op.execute("CREATE INDEX ix_price_ticks_ts ON price_ticks USING brin (ts)")
    op.execute("""
        CREATE TABLE bars_1m (
            symbol VARCHAR(32) NOT NULL,
            ts TIMESTAMP WITH TIME ZONE NOT NULL,
            open NUMERIC NOT NULL, high NUMERIC NOT NULL, low NUMERIC NOT NULL, close NUMERIC NOT NULL,
            volume NUMERIC,
            provider VARCHAR(32) NOT NULL,
            CONSTRAINT pk_bars_1m PRIMARY KEY (symbol, ts)
        ) PARTITION BY RANGE (ts)""")
    op.execute("CREATE INDEX ix_bars_1m_ts ON bars_1m USING brin (ts)")
    op.execute("""
        CREATE TABLE bars_1d (
            symbol VARCHAR(32) NOT NULL,
            day DATE NOT NULL,
            ts TIMESTAMP WITH TIME ZONE NOT NULL,
            open NUMERIC NOT NULL, high NUMERIC NOT NULL, low NUMERIC NOT NULL, close NUMERIC NOT NULL,
            volume NUMERIC,
            provider VARCHAR(32) NOT NULL,
            CONSTRAINT pk_bars_1d PRIMARY KEY (symbol, day)
        ) PARTITION BY RANGE (day)""")
    for table in ("price_ticks", "bars_1m", "bars_1d"):
        op.execute(f"CREATE TABLE {table}_default PARTITION OF {table} DEFAULT")
    now = datetime.now(UTC)
    this = date(now.year, now.month, 1)
    for i in range(3):
        op.execute(_month("price_ticks", _add_months(this, i)))
    for i in range(-13, 3):
        op.execute(_month("bars_1m", _add_months(this, i)))
    for y in range(2015, now.year + 2):
        op.execute(f"CREATE TABLE IF NOT EXISTS bars_1d_y{y:04d} PARTITION OF bars_1d "
                   f"FOR VALUES FROM ('{y:04d}-01-01') TO ('{y + 1:04d}-01-01')")

    op.create_table(
        "price_coverage",
        sa.Column("symbol", sa.String(32), primary_key=True),
        sa.Column("kind", sa.String(4), primary_key=True),
        sa.Column("start_ts", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("end_ts", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("kind in ('1m', '1d')", name="ck_price_coverage_kind"),
        sa.CheckConstraint("start_ts < end_ts", name="ck_price_coverage_range"),
    )
    op.create_table(
        "price_backfill",
        sa.Column("symbol", sa.String(32), primary_key=True),
        sa.Column("kind", sa.String(4), primary_key=True),
        sa.Column("status", sa.String(16), nullable=False, server_default=sa.text("'pending'")),
        sa.Column("target_ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("cursor_ts", sa.DateTime(timezone=True), nullable=True),
        sa.Column("provider", sa.String(32), nullable=True),
        sa.Column("calls", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("bars", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("empty_chunks", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("note", sa.String(300), nullable=True),
        sa.Column("refreshed_on", sa.Date(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("kind in ('1m', '1d')", name="ck_price_backfill_kind"),
        sa.CheckConstraint("status in ('pending', 'done', 'error')", name="ck_price_backfill_status"),
    )
    op.create_table(
        "storico_sends",
        sa.Column("tipo", sa.String(8), primary_key=True),
        sa.Column("giorno", sa.Date(), primary_key=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("rows", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("message", sa.String(500), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("tipo in ('1d', '1m', 'prezzi')", name="ck_storico_sends_tipo"),
        sa.CheckConstraint("status in ('confirmed', 'rejected', 'failed', 'stale')",
                           name="ck_storico_sends_status"),
    )
    op.create_index("ix_storico_sends_sent_at", "storico_sends", ["sent_at"])


def downgrade() -> None:
    op.drop_index("ix_storico_sends_sent_at", table_name="storico_sends")
    op.drop_table("storico_sends")
    op.drop_table("price_backfill")
    op.drop_table("price_coverage")
    for table in ("bars_1d", "bars_1m", "price_ticks"):
        op.execute(f"DROP TABLE {table}")
