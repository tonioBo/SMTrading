"""«Storico dei prezzi»: the tables of migration 0059 and the partitions the worker keeps ready."""

from datetime import UTC, date, datetime

from sqlalchemy import text

from smtrading.storico import partitions
from smtrading.storico.models import include_object, is_partition_table


def test_partition_names():
    assert is_partition_table("price_ticks_y2026m12")
    assert is_partition_table("bars_1m_default")
    assert is_partition_table("bars_1d_y2015")
    assert not is_partition_table("price_ticks")
    assert not is_partition_table("bars_1d")
    assert not is_partition_table("orders")
    assert not is_partition_table(None)
    assert include_object(None, "price_ticks_y2026m12", "table", True, None) is False
    assert include_object(None, "price_ticks", "table", True, None) is True


def test_window():
    names = [n for n, _ in partitions.wanted(datetime(2026, 12, 2, tzinfo=UTC))]
    assert names[:3] == ["price_ticks_y2026m12", "price_ticks_y2027m01", "price_ticks_y2027m02"]
    assert "bars_1m_y2025m11" in names and "bars_1m_y2027m02" in names and "bars_1m_y2025m10" not in names
    assert "bars_1d_y2015" in names and "bars_1d_y2027" in names and "bars_1d_y2028" not in names
    ddl = partitions.month_ddl("price_ticks", date(2026, 12, 1))
    assert "FROM ('2026-12-01 00:00:00+00') TO ('2027-01-01 00:00:00+00')" in ddl


async def test_tables_and_partitions(db_session):
    have = await partitions.existing(db_session)
    now = datetime.now(UTC)
    for name, _ in partitions.wanted(now):
        assert name in have, name
    for t in ("price_ticks_default", "bars_1m_default", "bars_1d_default"):
        assert t in have
    for t in ("price_coverage", "price_backfill", "storico_sends"):
        assert await db_session.scalar(text(f"SELECT count(*) FROM {t}")) == 0


async def test_ensure_partitions_creates_the_missing_ones_once(db_session):
    later = datetime(2031, 5, 10, tzinfo=UTC)
    created = await partitions.ensure_partitions(db_session, later)
    assert "price_ticks_y2031m07" in created and "bars_1d_y2032" in created
    assert await partitions.ensure_partitions(db_session, later) == []
    # a row lands in its month, an odd one in the default partition
    await db_session.execute(text(
        "INSERT INTO price_ticks (symbol, ts, last, provider) VALUES "
        "('AAPL', '2031-06-01T10:00:00+00', 1, 'x'), ('AAPL', '1999-01-01T00:00:00+00', 1, 'x')"))
    where = dict((await db_session.execute(text(
        "SELECT extract(year from ts)::int, tableoid::regclass::text FROM price_ticks WHERE symbol = 'AAPL'"))).all())
    assert where == {2031: "price_ticks_y2031m06", 1999: "price_ticks_default"}
    closed = await partitions.closed_tick_partitions(db_session, later)
    assert "price_ticks_y2031m04" not in closed and "price_ticks_y2031m05" not in closed
    assert all(n < "price_ticks_y2031m05" for n in closed)


async def test_daily_bars_are_keyed_by_day(db_session):
    await db_session.execute(text(
        "INSERT INTO bars_1d (symbol, day, ts, open, high, low, close, volume, provider) VALUES "
        "('ENI.MI', '2026-11-30', '2026-11-29T23:00:00+00', 1, 2, 0.5, 1.5, 10, 'yahoo')"))
    n = await db_session.scalar(text(
        "INSERT INTO bars_1d (symbol, day, ts, open, high, low, close, volume, provider) VALUES "
        "('ENI.MI', '2026-11-30', '2026-11-30T00:00:00+00', 1, 2, 0.5, 1.6, 10, 'twelvedata') "
        "ON CONFLICT (symbol, day) DO NOTHING RETURNING 1"))
    assert n is None
