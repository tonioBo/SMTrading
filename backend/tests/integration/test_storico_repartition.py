"""`storico.repartition`: the rows of the default partitions of the bars moved into months / years of their own —
dry run first (nothing changes), then the move, idempotent, and an interrupted run resumed."""

from datetime import UTC, date, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from smtrading.storico import repartition


async def _sql(url: str, sql: str, **params):
    engine = create_async_engine(url, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as conn:
            res = await conn.execute(text(sql), params)
            return res.all() if res.returns_rows else []
    finally:
        await engine.dispose()


async def _seed(url: str) -> None:
    # minutes of 2022-2023 (before the window: default partition), one of this month (its partition)
    start = datetime(2022, 7, 30, 14, 0, tzinfo=UTC)
    rows = [(f"S{i % 3}", start + timedelta(days=i * 9, minutes=i)) for i in range(60)]
    rows.append(("S0", datetime.now(UTC).replace(second=0, microsecond=0)))
    for sym, ts in rows:
        await _sql(url, "INSERT INTO bars_1m (symbol, ts, open, high, low, close, volume, provider) "
                        "VALUES (:s, :t, 1, 2, 0.5, 1.5, 10, 'yahoo')", s=sym, t=ts)
    for y in (1990, 1991, 2014, 2020):
        d = date(y, 3, 5)
        await _sql(url, "INSERT INTO bars_1d (symbol, day, ts, open, high, low, close, volume, provider) "
                        "VALUES ('S0', :d, :t, 1, 2, 0.5, 1.5, 10, 'yahoo')",
                   d=d, t=datetime(d.year, d.month, d.day, 21, tzinfo=UTC))


async def _where(url: str, table: str) -> dict[str, int]:
    return {r[0]: r[1] for r in await _sql(url, f"SELECT tableoid::regclass::text, count(*) FROM {table} GROUP BY 1")}


async def test_dry_run_then_move_into_partitions(fresh_db):
    url = fresh_db
    await _seed(url)
    before_1m, before_1d = await _where(url, "bars_1m"), await _where(url, "bars_1d")
    assert before_1m["bars_1m_default"] == 60 and before_1d["bars_1d_default"] == 3

    plans = await repartition.run(url, ["bars_1d", "bars_1m"], apply=False)
    assert [p.rows for p in plans] == [3, 60]
    assert [repartition.SPECS["bars_1d"].partition_name(u) for u in plans[0].missing] == [
        "bars_1d_y1990", "bars_1d_y1991", "bars_1d_y2014"]
    assert plans[1].missing[0] == date(2022, 7, 1)
    assert "nessuna riga" not in repartition.describe(plans[1])
    assert await _where(url, "bars_1m") == before_1m  # a dry run changes nothing

    await repartition.run(url, ["bars_1d", "bars_1m"], apply=True, batch_days=30)
    after_1m, after_1d = await _where(url, "bars_1m"), await _where(url, "bars_1d")
    assert sum(after_1m.values()) == 61 and sum(after_1d.values()) == 4
    assert "bars_1m_default" not in after_1m and "bars_1d_default" not in after_1d
    assert after_1m["bars_1m_y2022m07"] == 1 and after_1d["bars_1d_y1990"] == 1
    gone = await _sql(url, "SELECT to_regclass('public.bars_1m_default_old'), to_regclass('public.bars_1d_default_old')")
    assert gone == [(None, None)]
    # the default partitions are there again, empty, for the rare odd row
    assert await _sql(url, "SELECT count(*) FROM bars_1m_default") == [(0,)]
    await _sql(url, "INSERT INTO bars_1d (symbol, day, ts, open, high, low, close, provider) "
                    "VALUES ('S9', '1970-01-02', '1970-01-02T21:00:00+00', 1, 1, 1, 1, 'x')")
    assert (await _where(url, "bars_1d"))["bars_1d_default"] == 1
    # again: only that row moves
    plans = await repartition.run(url, ["bars_1d", "bars_1m"], apply=True)
    assert [p.rows for p in plans] == [1, 0]
    assert (await _where(url, "bars_1d")).get("bars_1d_y1970") == 1


async def test_an_interrupted_run_goes_on(fresh_db):
    url = fresh_db
    await _seed(url)
    plan = (await repartition.run(url, ["bars_1m"], apply=False))[0]
    engine = create_async_engine(url, isolation_level="AUTOCOMMIT")
    try:
        await repartition._detach(engine, plan)  # stopped right after the detach
    finally:
        await engine.dispose()
    # a row written meanwhile into a new partition, also still in the old table: the new one wins
    await _sql(url, "INSERT INTO bars_1m (symbol, ts, open, high, low, close, volume, provider) "
                    "SELECT symbol, ts, 9, 9, 9, 9, 9, 'alpaca' FROM bars_1m_default_old ORDER BY ts LIMIT 1")
    again = (await repartition.run(url, ["bars_1m"], apply=True))[0]
    assert again.detached and again.rows == 60
    where = await _where(url, "bars_1m")
    assert sum(where.values()) == 61 and "bars_1m_default" not in where
    assert await _sql(url, "SELECT count(*) FROM bars_1m WHERE provider = 'alpaca'") == [(1,)]
