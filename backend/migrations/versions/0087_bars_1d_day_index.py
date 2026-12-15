"""Revisione velocità 15/12/2026: an index on `bars_1d (day)`.

The daily bars are keyed by (symbol, day): every read of one day (the nightly «storico» for Sestante, `WHERE day =
:d`, about 1,400 days a night, and its list of the days with bars) read a whole year partition. Now one index per
year partition, built with CREATE INDEX CONCURRENTLY (no lock on the writes of the backfill and of the price
stream), outside the migration's transaction, then the parent's index `ix_bars_1d_day` (ON ONLY) with every
partition's attached: the partitions created later (`storico.partitions.year_ddl`, the worker) get theirs at once.

Idempotent: an index already there and valid is kept, an invalid one (a concurrent build interrupted) is built again,
an index already attached is not attached again.

Downgrade: the parent's index dropped, the partitions' with it (and any left unattached).

Revision ID: 0087
"""
import sqlalchemy as sa
from alembic import op

revision = "0087"
down_revision = "0086"
branch_labels = None
depends_on = None

PARENT = "ix_bars_1d_day"


def _partitions(conn) -> list[str]:
    return list(conn.execute(sa.text(
        "SELECT c.relname FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
        "JOIN pg_class p ON p.oid = i.inhparent WHERE p.relname = 'bars_1d' ORDER BY c.relname")).scalars())


def _valid(conn, index: str) -> bool | None:
    """True / False (an interrupted concurrent build) / None (no such index)."""
    return conn.execute(sa.text(
        "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid WHERE c.relname = :n"),
        {"n": index}).scalar()


def _attached(conn, index: str) -> bool:
    return conn.execute(sa.text(
        "SELECT 1 FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
        "JOIN pg_class p ON p.oid = i.inhparent WHERE c.relname = :c AND p.relname = :p"),
        {"c": index, "p": PARENT}).scalar() is not None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        conn = op.get_bind()
        parts = _partitions(conn)
        for part in parts:
            index = f"{part}_day_idx"
            state = _valid(conn, index)
            if state is False:
                op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {index}")
            if state is not True:
                op.execute(f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {index} ON {part} (day)")
        op.execute(f"CREATE INDEX IF NOT EXISTS {PARENT} ON ONLY bars_1d (day)")
        for part in parts:
            index = f"{part}_day_idx"
            if not _attached(conn, index):
                op.execute(f"ALTER INDEX {PARENT} ATTACH PARTITION {index}")


def downgrade() -> None:
    conn = op.get_bind()
    op.execute(f"DROP INDEX IF EXISTS {PARENT}")
    for part in _partitions(conn):
        op.execute(f"DROP INDEX IF EXISTS {part}_day_idx")
