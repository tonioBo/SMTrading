"""The partitions of the price history: `price_ticks` and `bars_1m` by month, `bars_1d` by year, each with a
`_default` partition for the rare row outside every range (a quote stamped years ago).

`ensure_partitions` (the worker, once a day) creates the ones missing in the window it keeps ready: ticks from this
month to +AHEAD_MONTHS, minute bars from BACK_MONTHS_1M ago (the backfill's year) to +AHEAD_MONTHS, daily bars from
FIRST_YEAR_1D to next year. Idempotent; a partition that cannot be created (rows already in the default partition for
its range) is logged and skipped."""

import logging
from datetime import date, datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger("smtrading.storico")

AHEAD_MONTHS = 2
BACK_MONTHS_1M = 13
FIRST_YEAR_1D = 2015


def _add_months(d: date, n: int) -> date:
    m = d.year * 12 + d.month - 1 + n
    return date(m // 12, m % 12 + 1, 1)


def month_name(table: str, d: date) -> str:
    return f"{table}_y{d.year:04d}m{d.month:02d}"


def year_name(table: str, year: int) -> str:
    return f"{table}_y{year:04d}"


def month_ddl(table: str, first: date) -> str:
    nxt = _add_months(first, 1)
    return (f"CREATE TABLE IF NOT EXISTS {month_name(table, first)} PARTITION OF {table} "
            f"FOR VALUES FROM ('{first.isoformat()} 00:00:00+00') TO ('{nxt.isoformat()} 00:00:00+00')")


def year_ddl(table: str, year: int) -> str:
    return (f"CREATE TABLE IF NOT EXISTS {year_name(table, year)} PARTITION OF {table} "
            f"FOR VALUES FROM ('{year:04d}-01-01') TO ('{year + 1:04d}-01-01')")


def default_ddl(table: str) -> str:
    return f"CREATE TABLE IF NOT EXISTS {table}_default PARTITION OF {table} DEFAULT"


def wanted(now: datetime) -> list[tuple[str, str]]:
    """(partition name, DDL) of every partition the window wants, at `now`."""
    this = date(now.year, now.month, 1)
    out = [(month_name("price_ticks", _add_months(this, i)), month_ddl("price_ticks", _add_months(this, i)))
           for i in range(AHEAD_MONTHS + 1)]
    out += [(month_name("bars_1m", _add_months(this, i)), month_ddl("bars_1m", _add_months(this, i)))
            for i in range(-BACK_MONTHS_1M, AHEAD_MONTHS + 1)]
    out += [(year_name("bars_1d", y), year_ddl("bars_1d", y)) for y in range(FIRST_YEAR_1D, now.year + 2)]
    return out


async def existing(session: AsyncSession) -> set[str]:
    rows = await session.execute(text(
        "SELECT c.relname FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
        "JOIN pg_class p ON p.oid = i.inhparent WHERE p.relname IN ('price_ticks', 'bars_1m', 'bars_1d')"))
    return {r[0] for r in rows}


async def ensure_partitions(session: AsyncSession, now: datetime) -> list[str]:
    """Create the missing partitions of the window (each in its own savepoint); returns the names created."""
    have = await existing(session)
    created = []
    for name, ddl in wanted(now):
        if name in have:
            continue
        try:
            async with session.begin_nested():
                await session.execute(text(ddl))
            created.append(name)
        except Exception as e:  # noqa: BLE001  rows of its range in the default partition: logged, skipped
            log.warning("storico: partition %s not created (%s)", name, type(e).__name__)
    if created:
        log.info("storico: partitions created: %s", ", ".join(created))
    return created


async def closed_tick_partitions(session: AsyncSession, now: datetime) -> list[str]:
    """The `price_ticks` month partitions before the current month (the monthly backup copies them)."""
    current = month_name("price_ticks", date(now.year, now.month, 1))
    return sorted(n for n in await existing(session)
                  if n.startswith("price_ticks_y") and n < current)
