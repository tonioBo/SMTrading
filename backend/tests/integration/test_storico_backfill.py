"""«Storico dei prezzi»: the backfill, the evening refresh and the worker job, against a fake router."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
import redis.asyncio as aioredis
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.common.db import make_engine
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.marketdata import quota, streaming
from smtrading.marketdata.router import HistoryAnswer
from smtrading.marketdata.types import Bar, Timeframe
from smtrading.storico import backfill, jobs, store
from smtrading.storico.models import PriceBackfill

D = Decimal
NOW = datetime(2026, 12, 2, 1, 0, tzinfo=UTC)  # 02:00 in Rome: the night window


def bar(ts, c="10"):
    return Bar(ts, D(c), D(c), D(c), D(c), D(5))


class FakeRouter:
    """history_bars answers from `script(symbol, tf, start, end)`; every call is recorded."""

    def __init__(self, script):
        self.script, self.calls = script, []

    async def history_bars(self, symbol, tf, start, end, *, allow=None):
        self.calls.append((symbol, tf, start, end))
        if allow is not None and not await allow("fake", quota.Budget(60, 100, 1000)):
            return HistoryAnswer(symbol, None, None, False, end, skipped=["fake"])
        return self.script(symbol, tf, start, end)


def daily(symbol, tf, start, end):
    bars, d = [], start
    while d < end:
        if d.weekday() < 5:
            bars.append(bar(d + timedelta(hours=5)))
        d += timedelta(days=1)
    return HistoryAnswer(symbol, bars, "fake", True, start)


@pytest.fixture
async def env(fresh_db, redis_url):
    engine = make_engine(fresh_db)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    async with sm() as s:
        await s.execute(text("UPDATE instruments SET active = false"))
        for sym in ("AAPL", "MSFT"):
            s.add(Instrument(symbol=sym, name=sym, asset_class=AssetClass.us_equity, market="NASDAQ",
                             currency="USD"))
        await s.commit()
    redis = aioredis.from_url(redis_url, decode_responses=True)
    await redis.flushdb()
    await streaming.track(redis, ["AAPL", "MSFT"], source="watchlists")  # followed: their minute history too
    yield sm, redis
    await redis.aclose()
    await engine.dispose()


async def _rows(sm):
    async with sm() as s:
        return {(r.symbol, r.kind): r for r in (await s.scalars(select(PriceBackfill))).all()}


async def test_daily_backfill_in_one_call_per_symbol(env):
    sm, redis = env

    def script(symbol, tf, start, end):
        if tf == Timeframe.d1:
            return daily(symbol, tf, start, end)
        return HistoryAnswer(symbol, [], "fake", False, end)

    router = FakeRouter(script)
    res = await backfill.backfill_pass(sm, router, NOW, calls=2, redis=redis)
    assert res.calls == 2 and res.done == 2
    assert [c[1] for c in router.calls] == [Timeframe.d1, Timeframe.d1]  # daily first
    rows = await _rows(sm)
    assert rows[("AAPL", "1d")].status == "done" and rows[("AAPL", "1m")].status == "pending"
    async with sm() as s:
        start = backfill.target_of("1d", NOW)
        assert await store.covered_until(s, "AAPL", "1d", start) == NOW.replace(hour=0)
        n = await s.scalar(text("SELECT count(*) FROM bars_1d WHERE symbol = 'AAPL'"))
    assert n > 2500
    assert int(await redis.hget(f"storico:righe:{datetime.now(UTC).date()}", "1d")) == 2 * n


async def test_minute_backfill_moves_backwards_and_ends_with_the_history(env):
    sm, redis = env
    first_day = NOW.replace(hour=0) - timedelta(days=10)

    def script(symbol, tf, start, end):
        if tf == Timeframe.d1:
            return daily(symbol, tf, start, end)
        if end <= first_day:
            return HistoryAnswer(symbol, [], "fake", False, end)
        lo = max(start, first_day)
        bars = [bar(lo + timedelta(minutes=i)) for i in range(0, int((end - lo).total_seconds() // 60), 60)]
        return HistoryAnswer(symbol, bars, "fake", lo == start, bars[0].ts)

    router = FakeRouter(script)
    await backfill.backfill_pass(sm, router, NOW, calls=10, redis=redis)
    rows = await _rows(sm)
    aapl = rows[("AAPL", "1m")]
    assert aapl.status == "done" and "storia del fornitore fake" in aapl.note
    assert aapl.cursor_ts == first_day
    minute_calls = [c for c in router.calls if c[0] == "AAPL" and c[1] == Timeframe.m1]
    assert minute_calls[0][3] == NOW.replace(hour=0) and minute_calls[1][3] == minute_calls[0][2]
    async with sm() as s:
        assert await store.covered_until(s, "AAPL", "1m", first_day) == NOW.replace(hour=0)


async def test_quota_share_and_errors_leave_rows_pending(env, monkeypatch):
    sm, redis = env
    await quota.count(redis, "fake", 60)  # 60% of its hourly budget used: not for the backfill
    router = FakeRouter(daily)
    res = await backfill.backfill_pass(sm, router, datetime.now(UTC), calls=5, redis=redis)
    assert res.bars == 0 and all(r.status == "pending" for r in (await _rows(sm)).values())
    await redis.delete(*await redis.keys("quota:*"), *await redis.keys("rl:*"))

    def boom(symbol, tf, start, end):
        return HistoryAnswer(symbol, None, None, False, end, {"fake": "RuntimeError: down"})

    res = await backfill.backfill_pass(sm, FakeRouter(boom), NOW, calls=3, redis=redis)
    assert res.errors == 3
    rows = await _rows(sm)
    assert rows[("AAPL", "1d")].note == "fake: RuntimeError: down" and rows[("AAPL", "1d")].status == "pending"

    def unsupported(symbol, tf, start, end):
        return HistoryAnswer(symbol, None, None, False, end, {}, True)

    await backfill.backfill_pass(sm, FakeRouter(unsupported), NOW, calls=10, redis=redis)
    assert all(r.status == "done" for r in (await _rows(sm)).values())


async def test_evening_refresh_and_adjusted_history(env):
    sm, redis = env
    router = FakeRouter(daily)
    await backfill.backfill_pass(sm, router, NOW, calls=2, redis=redis)
    async with sm() as s:  # a stored close of the last week far from the new one: a split
        await s.execute(text("UPDATE bars_1d SET close = 40 WHERE symbol = 'MSFT' AND day > :d"),
                        {"d": (NOW - timedelta(days=5)).date()})
        await s.execute(text("INSERT INTO storico_sends (tipo, giorno, status) VALUES ('1d', :d, 'confirmed')"),
                        {"d": date(2020, 5, 5)})
        await s.commit()
    today = date(2026, 12, 1)
    res = await backfill.refresh_pass(sm, router, NOW, today, calls=10, redis=redis)
    assert res.refreshed == 2 and res.reset == 1
    rows = await _rows(sm)
    assert rows[("MSFT", "1d")].status == "pending" and rows[("MSFT", "1d")].cursor_ts is None
    assert rows[("AAPL", "1d")].status == "done" and rows[("AAPL", "1d")].refreshed_on == today
    async with sm() as s:
        assert await s.scalar(text("SELECT count(*) FROM bars_1d WHERE symbol = 'MSFT'")) <= 7
        assert await s.scalar(text("SELECT status FROM storico_sends")) == "stale"
        assert await backfill.refresh_left(s, today) == 0
    assert (await backfill.refresh_pass(sm, router, NOW, today, calls=10, redis=redis)).calls == 0


async def test_ticks_to_minute_bars(env):
    sm, redis = env
    t = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
    async with sm() as s:
        await s.execute(text(
            "INSERT INTO price_ticks (symbol, ts, bid, ask, last, provider) VALUES "
            "('AAPL', :a, 1, 3, NULL, 'x'), ('AAPL', :b, NULL, NULL, 5, 'x'), ('AAPL', :c, NULL, NULL, 4, 'x'), "
            "('MSFT', :a, NULL, NULL, 7, 'x'), ('MSFT', :d, NULL, NULL, 8, 'x')"),
            {"a": t + timedelta(seconds=1), "b": t + timedelta(seconds=20), "c": t + timedelta(seconds=50),
             "d": t + timedelta(minutes=1, seconds=5)})
        await s.execute(text(
            "INSERT INTO bars_1m (symbol, ts, open, high, low, close, volume, provider) VALUES "
            "('MSFT', :t, 9, 9, 9, 9, 100, 'alpaca')"), {"t": t})
        await s.commit()
    await redis.set(jobs.CURSOR_KEY, t.isoformat())
    assert await jobs.ticks_to_bars(sm, redis, t + timedelta(minutes=4)) == 2
    async with sm() as s:
        rows = (await s.execute(text(
            "SELECT symbol, ts, open, high, low, close, volume, provider FROM bars_1m ORDER BY symbol, ts"))).all()
    assert [(r.symbol, r.ts.minute, r.open, r.high, r.low, r.close, r.volume, r.provider) for r in rows] == [
        ("AAPL", 0, D(2), D(5), D(2), D(4), None, "ticks"),
        ("MSFT", 0, D(9), D(9), D(9), D(9), D(100), "alpaca"),  # the stream's bar is kept
        ("MSFT", 1, D(8), D(8), D(8), D(8), None, "ticks"),
    ]
    assert await redis.get(jobs.CURSOR_KEY) == (t + timedelta(minutes=2)).isoformat()
    assert await jobs.ticks_to_bars(sm, redis, t + timedelta(minutes=4)) == 0


def test_windows():
    rome = jobs.ROME
    assert jobs.night(datetime(2026, 12, 2, 2, 0, tzinfo=rome))
    assert not jobs.night(datetime(2026, 12, 2, 10, 0, tzinfo=rome))
    assert jobs.night(datetime(2026, 12, 5, 15, 0, tzinfo=rome))  # Saturday
    assert jobs.evening(datetime(2026, 12, 2, 23, 0, tzinfo=rome))
    assert not jobs.evening(datetime(2026, 12, 2, 18, 0, tzinfo=rome))
    assert jobs.refresh_day(datetime(2026, 12, 3, 2, 0, tzinfo=rome)) == date(2026, 12, 2)
    assert jobs.refresh_day(datetime(2026, 12, 2, 23, 0, tzinfo=rome)) == date(2026, 12, 2)


async def test_job_pass_outside_the_windows_calls_nobody(env):
    sm, redis = env
    router = FakeRouter(daily)
    noon = datetime(2026, 12, 2, 11, 0, tzinfo=UTC)
    class On:
        storico_prezzi = True
    job = jobs.StoricoJob(sm, router, redis, clock=lambda: noon, settings=On())
    out = await job.tick()
    assert router.calls == [] and "passata" not in out
    night = jobs.StoricoJob(sm, router, redis, clock=lambda: NOW, calls=3, settings=On())
    out = await night.tick()
    assert out["passata"]["calls"] == 3 and out["recupero"] and out["aggiornamento_serale"] == "2026-12-01"

    class Off:
        storico_prezzi = False
    assert await jobs.StoricoJob(sm, router, redis, clock=lambda: NOW, settings=Off()).tick() == {}


async def test_minute_history_only_for_followed_symbols(env):
    """«Catalogo più grande»: the 1-minute backfill only for the symbols the price stream follows; a 1m row of a
    symbol no longer followed waits."""
    sm, redis = env
    await streaming.untrack(redis, ["MSFT"], source="watchlists")
    calls = []

    def script(symbol, tf, start, end):
        calls.append((symbol, tf))
        return daily(symbol, tf, start, end) if tf == Timeframe.d1 else HistoryAnswer(symbol, [], "fake", False, end)

    await backfill.backfill_pass(sm, FakeRouter(script), NOW, calls=10, redis=redis)
    rows = await _rows(sm)
    assert ("AAPL", "1m") in rows and ("MSFT", "1m") not in rows
    assert ("MSFT", Timeframe.m1) not in calls and ("AAPL", Timeframe.m1) in calls
    await streaming.track(redis, ["MSFT"], source="watchlists")
    await streaming.untrack(redis, ["AAPL"], source="watchlists")
    calls.clear()
    await backfill.backfill_pass(sm, FakeRouter(script), NOW, calls=10, redis=redis)
    assert ("MSFT", "1m") in await _rows(sm)
    assert ("AAPL", Timeframe.m1) not in calls  # pending, waiting to be followed again


class BatchRouter(FakeRouter):
    """A first provider that takes many symbols at once (Alpaca): `history_bars_many` answers `batch_symbols`
    completely, the others not at all."""

    def __init__(self, script, batch_symbols):
        super().__init__(script)
        self.batch_symbols, self.many_calls = set(batch_symbols), []

    async def history_bars_many(self, symbols, tf, start, end, *, allow=None):
        self.many_calls.append((tuple(symbols), tf, start, end))
        out = {s: self.script(s, tf, start, end) for s in symbols if s in self.batch_symbols}
        return out, 1


async def test_daily_backfill_and_evening_refresh_in_batches(env):
    sm, redis = env
    async with sm() as s:
        for sym in ("NVDA", "AMD"):
            s.add(Instrument(symbol=sym, name=sym, asset_class=AssetClass.us_equity, market="NASDAQ",
                             currency="USD"))
        await s.commit()

    def script(symbol, tf, start, end):
        return daily(symbol, tf, start, end) if tf == Timeframe.d1 else HistoryAnswer(symbol, [], "fake", False, end)

    router = BatchRouter(script, {"AAPL", "AMD", "MSFT"})  # NVDA: not in the batch answer
    res = await backfill.backfill_pass(sm, router, NOW, calls=3, redis=redis)
    assert len(router.many_calls) == 1 and set(router.many_calls[0][0]) == {"AAPL", "AMD", "MSFT", "NVDA"}
    assert router.many_calls[0][2] == backfill.target_of("1d", NOW)
    rows = await _rows(sm)
    assert all(rows[(s, "1d")].status == "done" for s in ("AAPL", "AMD", "MSFT"))
    assert rows[("NVDA", "1d")].status == "done"  # then one by one: the first single call of the pass
    assert [c[0] for c in router.calls] == ["NVDA", "AAPL"]  # NVDA's daily history, then AAPL's first minutes
    assert res.calls == 3 and res.done == 4
    async with sm() as s:
        assert await s.scalar(text("SELECT count(DISTINCT symbol) FROM bars_1d")) == 4

    today = date(2026, 12, 1)
    router = BatchRouter(script, {"AAPL", "AMD", "MSFT"})
    res = await backfill.refresh_pass(sm, router, NOW, today, calls=10, redis=redis)
    assert len(router.many_calls) == 1 and res.refreshed == 4
    assert [c[0] for c in router.calls] == ["NVDA"]  # left out of the batch: one by one
    assert res.calls == 2
    async with sm() as s:
        assert await backfill.refresh_left(s, today) == 0
