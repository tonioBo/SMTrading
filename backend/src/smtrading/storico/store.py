"""SQL of the price history: bars written and read, the coverage of the stored provider bars, ticks read.

Coverage: [start_ts, end_ts) intervals per (symbol, kind) where the stored provider bars are complete (a provider's
complete answer, `add_coverage`); overlapping or touching intervals are merged on write under a per-(symbol, kind)
advisory lock. `covered_until(start)` is the end of the interval holding `start`, if any.

Bars: `bars_1m` keyed by (symbol, ts), `bars_1d` by (symbol, day) with day = UTC date of (ts + 12 h) (`day_of`). A
provider's bars overwrite what is stored (its latest answer wins, a tick-built bar included); tick-built bars
(`provider = TICKS`) never overwrite. Rows repeated in one batch: the last one counts. A large batch of minute bars
(COPY_MIN rows or more: the backfill's pages) goes through COPY into a session temporary table and one upsert from
it (`_copy_1m`), much cheaper than the parameters of an `unnest`; `relaxed(session)` lets a backfill transaction
commit without waiting for the disk flush (`synchronous_commit = off`: a crash may lose its last bars, which the
backfill fetches again; the live writes keep their durability)."""

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.marketdata.types import Bar

TICKS = "ticks"  # the provider of a 1-minute bar built from the stored ticks
KINDS = ("1m", "1d")
_DAY_SHIFT = timedelta(hours=12)


def day_of(ts: datetime) -> date:
    """The trading day of a daily bar: providers stamp it at a midnight of their own (New York, Rome, UTC)."""
    return (ts + _DAY_SHIFT).date()


def _check(kind: str) -> str:
    if kind not in KINDS:
        raise ValueError(f"unknown kind {kind!r}")
    return kind


BarRow = tuple[str, datetime, Decimal, Decimal, Decimal, Decimal, Decimal | None, str]


def bar_rows(symbol: str, provider: str, bars: list[Bar]) -> list[BarRow]:
    return [(symbol, b.ts, b.open, b.high, b.low, b.close, b.volume, provider) for b in bars]


_UPSERT_1M = """
INSERT INTO bars_1m (symbol, ts, open, high, low, close, volume, provider)
SELECT * FROM unnest(CAST(:symbol AS varchar[]), CAST(:ts AS timestamptz[]), CAST(:o AS numeric[]),
                     CAST(:h AS numeric[]), CAST(:l AS numeric[]), CAST(:c AS numeric[]), CAST(:v AS numeric[]),
                     CAST(:provider AS varchar[]))
ON CONFLICT (symbol, ts) DO UPDATE SET open = excluded.open, high = excluded.high, low = excluded.low,
    close = excluded.close, volume = excluded.volume, provider = excluded.provider
"""

_UPSERT_1D = """
INSERT INTO bars_1d (symbol, day, ts, open, high, low, close, volume, provider)
SELECT * FROM unnest(CAST(:symbol AS varchar[]), CAST(:day AS date[]), CAST(:ts AS timestamptz[]),
                     CAST(:o AS numeric[]), CAST(:h AS numeric[]), CAST(:l AS numeric[]), CAST(:c AS numeric[]),
                     CAST(:v AS numeric[]), CAST(:provider AS varchar[]))
ON CONFLICT (symbol, day) DO UPDATE SET ts = excluded.ts, open = excluded.open, high = excluded.high,
    low = excluded.low, close = excluded.close, volume = excluded.volume, provider = excluded.provider
"""


COPY_MIN = 2_000
_COPY_TABLE = "storico_bars_1m_in"
_COPY_COLS = ("symbol", "ts", "open", "high", "low", "close", "volume", "provider")
_COPY_UPSERT = f"""
INSERT INTO bars_1m (symbol, ts, open, high, low, close, volume, provider)
SELECT symbol, ts, open, high, low, close, volume, provider FROM {_COPY_TABLE}
ON CONFLICT (symbol, ts) DO UPDATE SET open = excluded.open, high = excluded.high, low = excluded.low,
    close = excluded.close, volume = excluded.volume, provider = excluded.provider
"""


async def relaxed(session: AsyncSession) -> None:
    """This transaction commits without waiting for the disk flush (the backfill's writes)."""
    await session.execute(text("SET LOCAL synchronous_commit = off"))


async def _copy_1m(session: AsyncSession, rows: list[BarRow]) -> int | None:
    """COPY the rows into a temporary table, then one upsert. None when the driver has no COPY (not asyncpg)."""
    conn = await session.connection()
    raw = await conn.get_raw_connection()
    driver = getattr(raw, "driver_connection", None)
    if driver is None or not hasattr(driver, "copy_records_to_table"):
        return None
    await session.execute(text(
        f"CREATE TEMP TABLE IF NOT EXISTS {_COPY_TABLE} (symbol varchar, ts timestamptz, open numeric, "
        "high numeric, low numeric, close numeric, volume numeric, provider varchar) ON COMMIT DELETE ROWS"))
    await session.execute(text(f"TRUNCATE {_COPY_TABLE}"))
    await driver.copy_records_to_table(_COPY_TABLE, records=rows, columns=list(_COPY_COLS))
    result = await session.execute(text(_COPY_UPSERT))
    await session.execute(text(f"TRUNCATE {_COPY_TABLE}"))
    return int(getattr(result, "rowcount", 0) or 0)


async def write_bars(session: AsyncSession, kind: str, rows: list[BarRow]) -> int:
    """Upsert provider bars (not committed). Returns the rows written."""
    _check(kind)
    if not rows:
        return 0
    keyed: dict[tuple, BarRow] = {}
    for r in rows:
        keyed[(r[0], r[1] if kind == "1m" else day_of(r[1]))] = r
    uniq = list(keyed.values())
    if kind == "1m" and len(uniq) >= COPY_MIN:
        n = await _copy_1m(session, uniq)
        if n is not None:
            return n
    params: dict[str, Any] = {
        "symbol": [r[0] for r in uniq], "ts": [r[1] for r in uniq], "o": [r[2] for r in uniq],
        "h": [r[3] for r in uniq], "l": [r[4] for r in uniq], "c": [r[5] for r in uniq],
        "v": [r[6] for r in uniq], "provider": [r[7] for r in uniq]}
    if kind == "1d":
        params["day"] = [day_of(r[1]) for r in uniq]
    result = await session.execute(text(_UPSERT_1M if kind == "1m" else _UPSERT_1D), params)
    return int(getattr(result, "rowcount", 0) or 0)


async def add_coverage(session: AsyncSession, symbol: str, kind: str, start: datetime, end: datetime) -> None:
    """Merge [start, end) into the coverage of (symbol, kind) (not committed)."""
    _check(kind)
    if start >= end:
        return
    await session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"storico:{symbol}:{kind}"})
    rows = (await session.execute(text(
        "SELECT start_ts, end_ts FROM price_coverage WHERE symbol = :s AND kind = :k "
        "AND start_ts <= :e AND end_ts >= :b"), {"s": symbol, "k": kind, "b": start, "e": end})).all()
    lo = min([start, *(r[0] for r in rows)])
    hi = max([end, *(r[1] for r in rows)])
    if rows:
        await session.execute(text(
            "DELETE FROM price_coverage WHERE symbol = :s AND kind = :k AND start_ts <= :e AND end_ts >= :b"),
            {"s": symbol, "k": kind, "b": start, "e": end})
    await session.execute(text(
        "INSERT INTO price_coverage (symbol, kind, start_ts, end_ts) VALUES (:s, :k, :b, :e)"),
        {"s": symbol, "k": kind, "b": lo, "e": hi})


async def covered_until(session: AsyncSession, symbol: str, kind: str, at: datetime) -> datetime | None:
    _check(kind)
    return await session.scalar(text(
        "SELECT end_ts FROM price_coverage WHERE symbol = :s AND kind = :k AND start_ts <= :a AND end_ts > :a "
        "LIMIT 1"), {"s": symbol, "k": kind, "a": at})


async def drop_history(session: AsyncSession, symbol: str, kind: str, before: datetime | None = None,
                       since: datetime | None = None) -> None:
    """Forget the stored bars and the coverage of (symbol, kind) (an adjusted history: refetched); `before`: only
    the bars in [since, before) (a daily series taken again whole from one provider)."""
    _check(kind)
    await session.execute(text("DELETE FROM price_coverage WHERE symbol = :s AND kind = :k"),
                          {"s": symbol, "k": kind})
    table = "bars_1m" if kind == "1m" else "bars_1d"
    if before is None:
        await session.execute(text(f"DELETE FROM {table} WHERE symbol = :s"), {"s": symbol})
    else:
        await session.execute(text(f"DELETE FROM {table} WHERE symbol = :s AND ts < :b AND ts >= :a"),
                              {"s": symbol, "b": before, "a": since or datetime.min.replace(tzinfo=before.tzinfo)})


def _bar(r: Any) -> Bar:
    return Bar(ts=r.ts, open=r.open, high=r.high, low=r.low, close=r.close,
               volume=r.volume if r.volume is not None else Decimal(0))


async def read_bars(session: AsyncSession, symbol: str, kind: str, start: datetime, end: datetime, *,
                    providers_only: bool = True, limit: int | None = None) -> list[Bar]:
    """The stored bars with start <= ts < end, oldest first (the first `limit`). `providers_only`: without the bars
    built from ticks (what the router serves)."""
    rows = await read_bar_rows(session, symbol, kind, start, end, providers_only=providers_only, limit=limit)
    return [_bar(r) for r in rows]


async def read_bar_rows(session: AsyncSession, symbol: str, kind: str, start: datetime, end: datetime, *,
                        providers_only: bool = False, limit: int | None = None) -> list[Any]:
    _check(kind)
    where = "symbol = :s AND ts >= :b AND ts < :e"
    params: dict[str, Any] = {"s": symbol, "b": start, "e": end}
    if kind == "1d":  # partition pruning by day
        where += " AND day >= :db AND day <= :de"
        params.update(db=day_of(start) - timedelta(days=1), de=day_of(end) + timedelta(days=1))
    if providers_only:
        where += " AND provider <> :t"
        params["t"] = TICKS
    cols = "ts, open, high, low, close, volume, provider" + (", day" if kind == "1d" else "")
    sql = f"SELECT {cols} FROM {'bars_1m' if kind == '1m' else 'bars_1d'} WHERE {where} ORDER BY ts"
    if limit is not None:
        sql += " LIMIT :n"
        params["n"] = int(limit)
    return list((await session.execute(text(sql), params)).all())


async def read_ticks(session: AsyncSession, symbol: str, start: datetime, end: datetime, limit: int) -> list[Any]:
    return list((await session.execute(text(
        "SELECT ts, bid, ask, last, volume, provider FROM price_ticks WHERE symbol = :s AND ts >= :b AND ts < :e "
        "ORDER BY ts LIMIT :n"), {"s": symbol, "b": start, "e": end, "n": int(limit)})).all())
