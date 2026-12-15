"""«Storico dei prezzi»: the backfill, the evening refresh and the worker job, against a fake router."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from itertools import pairwise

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

    async def history_bars(self, symbol, tf, start, end, *, allow=None, only=None):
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


async def test_ticks_of_a_delayed_provider_still_make_minute_bars(env):
    """Review 15/12: Yahoo's ticks carry `regularMarketTime`, about 15 minutes back; they reach `price_ticks` after
    the cursor passed their minute. The delay tail (DELAY_TAIL) still makes their bar, and a bar of ours (provider
    ticks) made from part of a minute is completed when the rest of its ticks arrive; another provider's bar is
    never touched."""
    sm, redis = env
    t = datetime(2026, 12, 14, 10, 0, tzinfo=UTC)
    # the previous pass (at t+3) moved the cursor to t+1, long past the minute of the late ticks
    await redis.set(jobs.CURSOR_KEY, (t + timedelta(minutes=1)).isoformat())
    late = t - timedelta(minutes=13)
    async with sm() as s:
        await s.execute(text(
            "INSERT INTO price_ticks (symbol, ts, bid, ask, last, provider) VALUES "
            "('SAN.MC', :a, NULL, NULL, 10, 'yahoo'), ('BBVA.MC', :b, NULL, NULL, 20, 'yahoo')"),
            {"a": late + timedelta(seconds=5), "b": late + timedelta(seconds=7)})
        await s.execute(text(
            "INSERT INTO bars_1m (symbol, ts, open, high, low, close, volume, provider) VALUES "
            "('BBVA.MC', :t, 19, 19, 19, 19, 5, 'yahoo')"), {"t": late})
        await s.commit()
    assert await jobs.ticks_to_bars(sm, redis, t + timedelta(minutes=4)) == 1
    async with sm() as s:  # the rest of SAN.MC's minute arrives later still
        await s.execute(text(
            "INSERT INTO price_ticks (symbol, ts, bid, ask, last, provider) VALUES "
            "('SAN.MC', :a, NULL, NULL, 12, 'yahoo'), ('SAN.MC', :b, NULL, NULL, 9, 'yahoo')"),
            {"a": late + timedelta(seconds=30), "b": late + timedelta(seconds=50)})
        await s.commit()
    assert await jobs.ticks_to_bars(sm, redis, t + timedelta(minutes=5)) == 1
    assert await jobs.ticks_to_bars(sm, redis, t + timedelta(minutes=6)) == 0  # nothing new: nothing written
    async with sm() as s:
        rows = (await s.execute(text(
            "SELECT symbol, ts, open, high, low, close, volume, provider FROM bars_1m ORDER BY symbol"))).all()
    assert [(r.symbol, r.ts, r.open, r.high, r.low, r.close, r.volume, r.provider) for r in rows] == [
        ("BBVA.MC", late, D(19), D(19), D(19), D(19), D(5), "yahoo"),  # another provider's bar: kept
        ("SAN.MC", late, D(10), D(12), D(9), D(9), None, "ticks"),
    ]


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
    night = jobs.StoricoJob(sm, router, redis, clock=lambda: NOW, calls=2, night_calls=3, pace=None, settings=On())
    out = await night.tick()
    assert out["passata"]["calls"] == 3 and out["recupero"] and out["aggiornamento_serale"] == "2026-12-01"
    assert out["chiamate_max"] == 3 and out["flusso"] == "sip"

    class Off:
        storico_prezzi = False
    assert await jobs.StoricoJob(sm, router, redis, clock=lambda: NOW, settings=Off()).tick() == {}


class BatchRouter(FakeRouter):
    """A first provider that takes many symbols at once (Alpaca): `history_bars_many` answers `batch_symbols`
    completely, the others not at all."""

    def __init__(self, script, batch_symbols):
        super().__init__(script)
        self.batch_symbols, self.many_calls = set(batch_symbols), []

    async def history_bars_many(self, symbols, tf, start, end, *, allow=None):
        self.many_calls.append((tuple(symbols), tf, start, end))
        out = {s: self.script(s, tf, start, end) for s in symbols if s in self.batch_symbols}
        return {s: a for s, a in out.items() if a.complete}, 1  # the router keeps only the complete answers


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
    res = await backfill.backfill_pass(sm, router, NOW, calls=1, redis=redis)
    assert len(router.many_calls) == 1 and set(router.many_calls[0][0]) == {"AAPL", "AMD", "MSFT", "NVDA"}
    ten_years = NOW.replace(hour=0) - timedelta(days=round(365.25 * backfill.BATCH_YEARS_1D))
    assert router.many_calls[0][2] == ten_years  # the batch: the recent years only
    rows = await _rows(sm)
    assert rows[("AAPL", "1d")].cursor_ts == ten_years and rows[("AAPL", "1d")].status == "pending"
    assert rows[("NVDA", "1d")].cursor_ts is None and res.calls == 1 and router.calls == []

    res = await backfill.backfill_pass(sm, router, NOW, calls=20, redis=redis)
    rows = await _rows(sm)
    assert all(rows[(s, "1d")].status == "done" for s in ("AAPL", "AMD", "MSFT", "NVDA"))
    older = [c for c in router.calls if c[0] == "AAPL" and c[1] == Timeframe.d1]
    assert older == [("AAPL", Timeframe.d1, backfill.target_of("1d", NOW), ten_years)]  # then the older years
    assert ("NVDA", Timeframe.d1, backfill.target_of("1d", NOW), NOW.replace(hour=0)) in router.calls
    async with sm() as s:
        assert await s.scalar(text("SELECT count(DISTINCT symbol) FROM bars_1d")) == 4

    today = date(2026, 12, 1)
    router = BatchRouter(script, {"AAPL", "AMD", "MSFT"})
    res = await backfill.refresh_pass(sm, router, NOW, today, calls=10, redis=redis)
    assert len(router.many_calls) == 1 and res.refreshed == 4
    assert router.many_calls[0][3] == NOW - backfill.END_LAG  # the consolidated feed: 15 minutes old at least
    assert [c[0] for c in router.calls] == ["NVDA"]  # left out of the batch: one by one
    assert res.calls == 2
    async with sm() as s:
        assert await backfill.refresh_left(s, today) == 0


# 03/12/2026: SIP feed, faster nights, minutes of the whole catalog, deeper history


def test_pass_caps_by_time_window():
    class On:
        storico_prezzi = True
        storico_feed = "SIP"
    job = jobs.StoricoJob(None, None, None, settings=On())
    rome = jobs.ROME
    assert job.calls_for(datetime(2026, 12, 2, 2, 0, tzinfo=rome)) == jobs.NIGHT_CALLS_PER_PASS == 300
    assert job.calls_for(datetime(2026, 12, 5, 15, 0, tzinfo=rome)) == 300  # Saturday afternoon
    assert job.calls_for(datetime(2026, 12, 2, 23, 0, tzinfo=rome)) == jobs.CALLS_PER_PASS == 60  # the evening
    assert job.calls_for(datetime(2026, 12, 2, 7, 45, tzinfo=rome)) == 60
    assert job.feed() == "sip"
    On.storico_feed = "iex"
    assert job.feed() == "iex"
    On.storico_feed = "boh"
    assert job.feed() == "sip"


async def test_minutes_of_the_whole_catalog_followed_first_then_by_liquidity(env):
    """Every active instrument has a minute row; the followed ones (5 years) come first, then the others (1 year)
    by the traded value of their stored daily bars."""
    sm, redis = env
    async with sm() as s:
        for sym in ("NVDA", "AMD"):
            s.add(Instrument(symbol=sym, name=sym, asset_class=AssetClass.us_equity, market="NASDAQ",
                             currency="USD"))
        await s.commit()
    await streaming.untrack(redis, ["MSFT"], source="watchlists")  # followed: AAPL only
    price = {"AAPL": "1", "MSFT": "200", "NVDA": "300", "AMD": "100"}
    minute_calls = []

    def script(symbol, tf, start, end):
        if tf == Timeframe.d1:
            ans = daily(symbol, tf, start, end)
            return HistoryAnswer(symbol, [bar(b.ts, price[symbol]) for b in ans.bars], "fake", True, start)
        minute_calls.append(symbol)
        return HistoryAnswer(symbol, [], "fake", False, end)  # nothing: done after MAX_EMPTY_1M chunks

    await backfill.backfill_pass(sm, FakeRouter(script), NOW, calls=40, redis=redis)
    rows = await _rows(sm)
    assert {s for s, k in rows if k == "1m"} == {"AAPL", "MSFT", "NVDA", "AMD"}
    assert rows[("AAPL", "1m")].target_ts == NOW.replace(hour=0) - timedelta(days=5 * 365)
    assert rows[("MSFT", "1m")].target_ts == NOW.replace(hour=0) - timedelta(days=365)
    order = list(dict.fromkeys(minute_calls))
    assert order == ["AAPL", "NVDA", "MSFT", "AMD"]
    assert minute_calls[0] == "AAPL"


async def test_minute_batches_follow_the_priority(env):
    sm, redis = env
    async with sm() as s:
        s.add(Instrument(symbol="BTC-USD", name="BTC", asset_class=AssetClass.crypto, market="CRYPTO",
                         currency="USD"))
        await s.commit()
    day0 = NOW.replace(hour=0)

    def script(symbol, tf, start, end):
        if tf == Timeframe.d1:
            return daily(symbol, tf, start, end)
        return HistoryAnswer(symbol, [bar(start + timedelta(minutes=i)) for i in range(0, 600, 30)], "fake",
                             True, start)

    router = BatchRouter(script, {"AAPL", "MSFT"})
    await backfill.backfill_pass(sm, router, NOW, calls=4, redis=redis)
    minute = [c for c in router.many_calls if c[1] == Timeframe.m1]
    assert minute[0] == (("AAPL", "MSFT"), Timeframe.m1, day0 - backfill.CHUNK_1M, day0)  # BTC: alone in its class
    rows = await _rows(sm)
    assert rows[("AAPL", "1m")].cursor_ts == day0 - backfill.CHUNK_1M == rows[("MSFT", "1m")].cursor_ts


async def test_deeper_targets_reopen_rows_that_reached_the_old_one(env):
    sm, _ = env
    old_target = NOW.replace(hour=0) - timedelta(days=3653)
    async with sm() as s:
        await backfill.seed(s, NOW, {"AAPL"})
        await s.execute(text("UPDATE price_backfill SET target_ts = :t, cursor_ts = :t, status = 'done' "
                             "WHERE kind = '1d'"), {"t": old_target})
        await s.execute(text("UPDATE price_backfill SET note = 'storia del fornitore fake dal 01/01/2019', "
                             "cursor_ts = :c WHERE symbol = 'MSFT' AND kind = '1d'"),
                        {"c": datetime(2019, 1, 1, tzinfo=UTC)})
        await s.execute(text("UPDATE price_backfill SET target_ts = :t, cursor_ts = :t, status = 'done' "
                             "WHERE kind = '1m'"), {"t": NOW.replace(hour=0) - timedelta(days=365)})
        await s.commit()
    async with sm() as s:
        await backfill.seed(s, NOW, {"AAPL"})
        await s.commit()
    rows = await _rows(sm)
    aapl = rows[("AAPL", "1d")]
    assert aapl.status == "pending" and aapl.target_ts == backfill.target_of("1d", NOW)
    assert aapl.cursor_ts == old_target  # it goes on from where it stopped
    assert rows[("MSFT", "1d")].status == "done"  # the provider's history ended there: not again
    assert rows[("AAPL", "1m")].status == "pending"  # followed: 5 years now
    assert rows[("MSFT", "1m")].status == "done"


async def test_daily_history_ends_at_the_first_bar_a_provider_has(env):
    sm, redis = env
    first = datetime(1990, 3, 1, tzinfo=UTC)

    def script(symbol, tf, start, end):
        if tf == Timeframe.d1:
            ans = daily(symbol, tf, max(start, first), end)
            return HistoryAnswer(symbol, ans.bars, "fake", start >= first, ans.bars[0].ts)
        return HistoryAnswer(symbol, [], "fake", False, end)

    router = FakeRouter(script)
    await backfill.backfill_pass(sm, router, NOW, calls=2, redis=redis)
    rows = await _rows(sm)
    aapl = rows[("AAPL", "1d")]
    assert backfill.target_of("1d", NOW) < datetime(1987, 1, 1, tzinfo=UTC)
    assert aapl.status == "done" and "dal 01/03/1990" in aapl.note
    assert len([c for c in router.calls if c[0] == "AAPL" and c[1] == Timeframe.d1]) == 1


async def test_yahoo_minutes_stop_at_its_limit_without_looping(env):
    sm, redis = env
    calls = []

    def script(symbol, tf, start, end):
        if tf == Timeframe.d1:
            return daily(symbol, tf, start, end)
        calls.append((symbol, start, end))
        return HistoryAnswer(symbol, [bar(start + timedelta(hours=10))], "yahoo", True, start)

    await backfill.backfill_pass(sm, FakeRouter(script), NOW, calls=40, redis=redis)
    rows = await _rows(sm)
    aapl = rows[("AAPL", "1m")]
    assert aapl.status == "done" and "yahoo dà i minuti solo degli ultimi 30 giorni" in aapl.note
    mine = [c for c in calls if c[0] == "AAPL"]
    assert len(mine) == 5  # 29 days in chunks of 7: no call beyond the limit
    assert min(c[1] for c in mine) == NOW.replace(hour=0) - backfill.MINUTE_DEPTH["yahoo"]


async def test_pages_count_and_a_skipped_provider_does_not_stop_the_pass(env):
    """A router call that makes 3 HTTP requests (pages) costs 3 of the pass and 2 more in the quota counters; a row
    whose providers are all skipped waits while the others go on."""
    from smtrading.storico import context

    sm, redis = env

    class PagedRouter(FakeRouter):
        async def history_bars(self, symbol, tf, start, end, *, allow=None):
            self.calls.append((symbol, tf, start, end))
            if symbol == "AAPL":
                return HistoryAnswer(symbol, None, None, False, end, skipped=["yahoo"])
            context.hit("alpaca", 3)
            return self.script(symbol, tf, start, end)

    router = PagedRouter(daily)
    with context.use(context.HistoryContext()):
        res = await backfill.backfill_pass(sm, router, NOW, calls=6, redis=redis)
    assert res.calls == 6
    assert ("MSFT", Timeframe.d1) in [(c[0], c[1]) for c in router.calls]
    assert ("MSFT", Timeframe.m1) in [(c[0], c[1]) for c in router.calls]  # after the skipped AAPL rows
    rows = await _rows(sm)
    assert rows[("AAPL", "1d")].status == "pending" and rows[("AAPL", "1d")].note is None
    usage = (await quota.usage(redis, ["alpaca"]))["alpaca"]
    assert usage.hour == 4  # two calls, two extra pages each (the router counted the first)


async def test_a_pass_ends_at_its_deadline(env):
    from smtrading.storico import context

    sm, redis = env
    t = [0.0]

    class SlowRouter(FakeRouter):
        async def history_bars(self, symbol, tf, start, end, *, allow=None):
            t[0] += 100
            return await super().history_bars(symbol, tf, start, end, allow=allow)

    router = SlowRouter(daily)
    with context.use(context.HistoryContext(max_s=150, clock=lambda: t[0])):
        res = await backfill.backfill_pass(sm, router, NOW, calls=50, redis=redis)
    assert res.calls == 2 and len(router.calls) == 2


async def test_large_minute_batches_go_through_copy(env):
    sm, _ = env
    t0 = datetime(2026, 11, 2, tzinfo=UTC)
    rows = [("AAPL", t0 + timedelta(minutes=i), D(1), D(2), D("0.5"), D(i), D(7), "alpaca")
            for i in range(store.COPY_MIN + 10)]
    async with sm() as s:
        await s.execute(text("INSERT INTO bars_1m (symbol, ts, open, high, low, close, volume, provider) "
                             "VALUES ('AAPL', :t, 9, 9, 9, 9, NULL, 'ticks')"), {"t": t0})
        await store.relaxed(s)
        assert await store.write_bars(s, "1m", rows) == len(rows)
        await s.commit()
    async with sm() as s:
        assert await store.write_bars(s, "1m", rows[:store.COPY_MIN]) == store.COPY_MIN  # again: upserted
        await s.commit()
        n, first = (await s.execute(text(
            "SELECT count(*), min(provider) FROM bars_1m WHERE symbol = 'AAPL'"))).one()
        last = await s.scalar(text("SELECT close FROM bars_1m WHERE symbol = 'AAPL' ORDER BY ts DESC LIMIT 1"))
    assert n == len(rows) and first == "alpaca" and last == D(len(rows) - 1)


async def test_european_minutes_get_their_share_before_the_us_batches(env):
    """04/12/2026: the US minute batches took every request of the night and the European rows (Yahoo keeps 30
    days of minutes) lost a day of history a night. They now get SHALLOW_SHARE of a pass first."""
    sm, redis = env
    async with sm() as s:
        s.add(Instrument(symbol="SAP.DE", name="SAP", asset_class=AssetClass.eu_equity, market="XETRA",
                         currency="EUR"))
        await s.commit()

    def script(symbol, tf, start, end):
        if tf == Timeframe.d1:
            return daily(symbol, tf, start, end)
        return HistoryAnswer(symbol, [bar(start + timedelta(hours=10))], "yahoo" if symbol == "SAP.DE" else "fake",
                             True, start)

    router = BatchRouter(script, {"AAPL", "MSFT"})
    res = await backfill.backfill_pass(sm, router, NOW, calls=8, redis=redis)
    assert res.calls == 8
    sap = [c for c in router.calls if c[0] == "SAP.DE" and c[1] == Timeframe.m1]
    assert len(sap) == int(8 * backfill.SHALLOW_SHARE)
    rows = await _rows(sm)
    assert rows[("SAP.DE", "1m")].provider == "yahoo"
    assert rows[("SAP.DE", "1m")].cursor_ts == NOW.replace(hour=0) - 2 * backfill.CHUNK_1M
    assert [c for c in router.many_calls if c[1] == Timeframe.m1]  # the US batches still run


async def test_refresh_of_a_symbol_left_out_of_the_catalog_waits_for_tomorrow(env):
    # 05/12: five crypto deactivated by the liquidity check failed the evening refresh at every pass
    from smtrading.common.errors import ErrorCode, SMTError

    sm, redis = env
    await backfill.backfill_pass(sm, FakeRouter(daily), NOW, calls=2, redis=redis)

    def gone(symbol, tf, start, end):
        if symbol == "MSFT":
            raise SMTError(ErrorCode.SYMBOL_NOT_FOUND, "symbol not found", {"symbol": symbol})
        return daily(symbol, tf, start, end)

    today = date(2026, 12, 1)
    res = await backfill.refresh_pass(sm, FakeRouter(gone), NOW, today, calls=10, redis=redis)
    assert res.refreshed == 1 and res.errors == 0
    rows = await _rows(sm)
    assert rows[("MSFT", "1d")].refreshed_on == today  # not again tonight
    assert (await backfill.refresh_pass(sm, FakeRouter(gone), NOW, today, calls=10, redis=redis)).calls == 0


# 06/12/2026: a daily row closed by a late start (Alpaca's IEX feed, a provider skipped for its quota) gets a second
# chance; a deeper history from another provider gives the whole series (no seam between raw and adjusted prices)

SPLIT = datetime(2020, 8, 31, 5, tzinfo=UTC)  # a 4:1 split


def weekdays(first, close):
    """A provider's daily history of a symbol from `first` to NOW, the close of each day from `close(ts)`."""
    out, d = [], first
    while d < NOW.replace(hour=0):
        if d.weekday() < 5:
            out.append(bar(d, str(close(d))))
        d += timedelta(days=1)
    return out


def raw(ts):  # Alpaca: raw closes, 400 before the split and 100 after
    return 400 if ts < SPLIT else 100


def adjusted(ts):  # Yahoo: split-adjusted closes
    return 100


class ProvidersRouter:
    """The router's walk over the providers (`MarketDataRouter.history_bars`): each provider answers the daily bars
    it has in [start, end) (`series[name]`); the first complete answer wins, else the widest; `skip`: providers not
    allowed (quota). Minutes: nothing. `calls`: (provider, symbol, start, end) of the daily requests."""

    def __init__(self, series, skip=(), skip_whole=()):
        self.series, self.skip, self.skip_whole, self.calls = series, set(skip), set(skip_whole), []

    async def history_bars(self, symbol, tf, start, end, *, allow=None, only=None):
        if tf != Timeframe.d1:
            return HistoryAnswer(symbol, [], "x", False, end)
        best, skipped = None, []
        for name, bars in self.series.items():
            if only is not None and name != only:
                continue
            if name in self.skip or (only is not None and name in self.skip_whole):
                skipped.append(name)
                continue
            self.calls.append((name, symbol, start, end))
            got = [b for b in bars if start <= b.ts < end]
            first = min((b.ts for b in got), default=end)
            ans = HistoryAnswer(symbol, got, name, first <= start + timedelta(days=5), first, skipped=list(skipped))
            if ans.complete:
                return ans
            if best is None or first < best.rank:
                best = ans
        if best is not None:
            return HistoryAnswer(symbol, best.bars, best.provider, False, best.rank, skipped=skipped)
        return HistoryAnswer(symbol, None, None, False, end, skipped=skipped)


async def _only_aapl_daily(sm):
    async with sm() as s:
        await backfill.seed(s, NOW)
        await s.execute(text("UPDATE price_backfill SET status = 'done' WHERE kind = '1m' OR symbol <> 'AAPL'"))
        await s.commit()


async def _series(sm, symbol="AAPL"):
    async with sm() as s:
        return (await s.execute(text("SELECT day, close, provider FROM bars_1d WHERE symbol = :s ORDER BY day"),
                                {"s": symbol})).all()


def _jumps(rows):
    """Consecutive closes more than 20% apart."""
    return [(a.day, b.day) for a, b in pairwise(rows) if abs(b.close / a.close - 1) > D("0.2")]


async def test_a_late_start_is_probed_again_and_deepened_by_its_own_provider(env):
    """The IEX night: Alpaca's history from 27/07/2020 closes the row; a week later the probe asks the window before
    the first bar again, and the SIP feed (the same provider) gives the older years."""
    sm, redis = env
    await _only_aapl_daily(sm)
    iex = datetime(2020, 7, 27, 4, tzinfo=UTC)
    router = ProvidersRouter({"alpaca": weekdays(iex, adjusted)})
    await backfill.backfill_pass(sm, router, NOW, calls=20, redis=redis)
    row = (await _rows(sm))[("AAPL", "1d")]
    assert row.status == "done" and "dal 27/07/2020" in row.note and row.cursor_ts == iex
    assert row.probe_on == (NOW + backfill.PROBE).date()

    router.series["alpaca"] = weekdays(datetime(2016, 1, 4, 5, tzinfo=UTC), adjusted)  # SIP now
    router.calls.clear()
    await backfill.backfill_pass(sm, router, NOW + timedelta(days=1), calls=20, redis=redis)
    assert router.calls == []  # not due yet
    later = NOW + backfill.PROBE
    await backfill.backfill_pass(sm, router, later, calls=20, redis=redis)
    assert [c[0] for c in router.calls] == ["alpaca"] and router.calls[0][3] == iex  # the window before the first bar
    row = (await _rows(sm))[("AAPL", "1d")]
    assert row.status == "done" and "dal 04/01/2016" in row.note and row.provider == "alpaca"
    assert row.empty_chunks == 0 and row.probe_on == (later + backfill.PROBE).date()
    rows = await _series(sm)
    assert rows[0].day == date(2016, 1, 4) and {r.provider for r in rows} == {"alpaca"} and not _jumps(rows)
    async with sm() as s:
        assert await store.covered_until(s, "AAPL", "1d", datetime(2016, 1, 4, 5, tzinfo=UTC)) is not None


async def test_a_deeper_provider_gives_the_whole_series_without_a_seam(env):
    """Alpaca (raw closes) from 2016, Yahoo (split-adjusted) from 1990 but skipped for its quota the first night:
    the row closes at Alpaca's first bar and is probed the next day; Yahoo's older bars are not joined to Alpaca's
    raw ones (a 4x jump at the seam): the whole series comes from Yahoo."""
    sm, redis = env
    await _only_aapl_daily(sm)
    router = ProvidersRouter({"alpaca": weekdays(datetime(2016, 1, 4, 5, tzinfo=UTC), raw),
                              "yahoo": weekdays(datetime(1990, 1, 2, tzinfo=UTC), adjusted)}, skip={"yahoo"})
    await backfill.backfill_pass(sm, router, NOW, calls=20, redis=redis)
    row = (await _rows(sm))[("AAPL", "1d")]
    assert row.status == "done" and row.provider == "alpaca"
    assert row.probe_on == (NOW + backfill.PROBE_SOON).date()  # a provider was not asked: soon again
    tomorrow = NOW + backfill.PROBE_SOON
    await backfill.backfill_pass(sm, router, tomorrow, calls=20, redis=redis)  # Yahoo skipped again: 2 days
    assert (await _rows(sm))[("AAPL", "1d")].probe_on == (tomorrow + 2 * backfill.PROBE_SOON).date()

    router.skip.clear()
    router.calls.clear()
    tomorrow += 2 * backfill.PROBE_SOON
    await backfill.backfill_pass(sm, router, tomorrow, calls=20, redis=redis)
    target = backfill.target_of("1d", tomorrow)
    assert [c[0] for c in router.calls] == ["alpaca", "yahoo", "yahoo"]
    assert router.calls[2][2:] == (target, tomorrow.replace(hour=0))  # the whole series, from Yahoo alone
    rows = await _series(sm)
    assert {r.provider for r in rows} == {"yahoo"} and rows[0].day == date(1990, 1, 2)
    assert not _jumps(rows)  # the seam test: no jump where Alpaca's raw closes were
    row = (await _rows(sm))[("AAPL", "1d")]
    assert row.provider == "yahoo" and row.status == "done" and "dal 02/01/1990" in row.note
    async with sm() as s:
        assert await store.covered_until(s, "AAPL", "1d", datetime(1990, 1, 2, tzinfo=UTC)) == \
            tomorrow.replace(hour=0)


async def test_no_provider_with_more_history_stays_cheap(env):
    """A probe that finds nothing older closes the row again, the next one twice as far (PROBE, 2x, 4x, ...): no
    loop, no request in between."""
    sm, redis = env
    await _only_aapl_daily(sm)
    first = datetime(2016, 1, 4, 5, tzinfo=UTC)
    router = ProvidersRouter({"alpaca": weekdays(first, raw), "yahoo": weekdays(first, raw)})
    await backfill.backfill_pass(sm, router, NOW, calls=20, redis=redis)
    when, waits = NOW, []
    for _ in range(3):
        row = (await _rows(sm))[("AAPL", "1d")]
        due = datetime.combine(row.probe_on, NOW.timetz())
        waits.append((due - when).days)
        router.calls.clear()
        await backfill.backfill_pass(sm, router, due - timedelta(days=1), calls=20, redis=redis)
        assert router.calls == []
        await backfill.backfill_pass(sm, router, due, calls=20, redis=redis)
        assert len(router.calls) == 2  # each provider once, for the window before the first bar
        await backfill.backfill_pass(sm, router, due, calls=20, redis=redis)
        assert len(router.calls) == 2  # not again in the same night
        when = due
    assert waits == [7, 14, 28]
    row = (await _rows(sm))[("AAPL", "1d")]
    assert row.cursor_ts == first and row.status == "done" and row.empty_chunks == 3
    assert {r.provider for r in await _series(sm)} == {"alpaca"}


async def test_a_stored_series_with_a_seam_is_taken_whole_from_one_provider(env):
    """The nights of 03/12: Yahoo's split-adjusted years joined to Alpaca's raw ones (a seam with a 4x jump), the row
    closed by a provider whose history ends there. Its probe finds nothing older, sees the seam and takes the whole
    series again from the row's provider."""
    sm, redis = env
    await _only_aapl_daily(sm)
    yahoo = weekdays(datetime(2007, 2, 23, tzinfo=UTC), adjusted)
    body = datetime(2016, 12, 5, 5, tzinfo=UTC)
    async with sm() as s:
        await store.write_bars(s, "1d", store.bar_rows("AAPL", "yahoo", [b for b in yahoo if b.ts < body]))
        await store.write_bars(s, "1d", store.bar_rows("AAPL", "alpaca", weekdays(body, raw)))
        await s.execute(text("UPDATE price_backfill SET status = 'done', provider = 'yahoo', cursor_ts = :c, "
                             "note = 'storia del fornitore yahoo dal 23/02/2007', probe_on = :d "
                             "WHERE symbol = 'AAPL' AND kind = '1d'"),
                        {"c": datetime(2007, 2, 23, tzinfo=UTC), "d": NOW.date()})
        await s.commit()
    assert _jumps(await _series(sm))
    router = ProvidersRouter({"alpaca": weekdays(datetime(2016, 1, 4, 5, tzinfo=UTC), raw), "yahoo": yahoo})
    await backfill.backfill_pass(sm, router, NOW, calls=20, redis=redis)
    assert [c[0] for c in router.calls] == ["alpaca", "yahoo", "yahoo"]
    rows = await _series(sm)
    assert {r.provider for r in rows} == {"yahoo"} and not _jumps(rows) and rows[0].day == date(2007, 2, 23)
    row = (await _rows(sm))[("AAPL", "1d")]
    assert row.status == "done" and row.probe_on == (NOW + backfill.PROBE * 2).date()  # nothing older: 2x


async def test_probes_per_pass_are_capped(env):
    sm, redis = env
    async with sm() as s:
        await backfill.seed(s, NOW)
        await s.execute(text("UPDATE price_backfill SET status = 'done', cursor_ts = :c, probe_on = :d, "
                             "note = 'storia del fornitore alpaca dal 04/01/2016'"),
                        {"c": datetime(2016, 1, 4, 5, tzinfo=UTC), "d": NOW.date()})
        await s.execute(text("UPDATE price_backfill SET probe_on = NULL WHERE kind = '1m'"))
        await s.commit()
    router = ProvidersRouter({"alpaca": []})
    await backfill.backfill_pass(sm, router, NOW, calls=20, redis=redis)  # 20 requests: one probe a pass
    assert len({c[1] for c in router.calls}) == 1


async def _stored_short_row(sm, symbol, provider, bars, first):
    async with sm() as s:
        await store.write_bars(s, "1d", store.bar_rows(symbol, provider, bars))
        await s.execute(text("UPDATE price_backfill SET status = 'done', provider = :p, cursor_ts = :c, bars = :n, "
                             "note = 'storia del fornitore', probe_on = :d WHERE symbol = :s AND kind = '1d'"),
                        {"p": provider, "c": first, "n": len(bars), "d": NOW.date(), "s": symbol})
        await s.commit()


async def test_a_crypto_series_keeps_its_provider(env):
    """Binance's BTC-USD from 2017, Yahoo's from 2014: the probe sees Yahoo deeper but the series stays Binance's
    (other day boundaries and volumes); nothing older, the next probe twice as far."""
    sm, redis = env
    async with sm() as s:
        s.add(Instrument(symbol="BTC-USD", name="Bitcoin", asset_class=AssetClass.crypto, market="CRYPTO",
                         currency="USD"))
        await s.commit()
    await _only_aapl_daily(sm)
    async with sm() as s:
        await s.execute(text("UPDATE price_backfill SET status = 'done' WHERE symbol <> 'BTC-USD'"))
        await s.commit()
    first = datetime(2017, 8, 17, tzinfo=UTC)
    binance = weekdays(first, raw)
    await _stored_short_row(sm, "BTC-USD", "binance", binance, first)
    router = ProvidersRouter({"binance": binance, "kraken": [],
                              "yahoo": weekdays(datetime(2014, 9, 17, tzinfo=UTC), adjusted)})
    await backfill.backfill_pass(sm, router, NOW, calls=20, redis=redis)
    assert [c[0] for c in router.calls] == ["binance", "kraken", "yahoo"]  # no whole series from Yahoo
    rows = await _series(sm, "BTC-USD")
    assert {r.provider for r in rows} == {"binance"} and len(rows) == len(binance)
    row = (await _rows(sm))[("BTC-USD", "1d")]
    assert row.provider == "binance" and row.status == "done" and row.cursor_ts == first
    assert row.note == "storia del fornitore binance dal 17/08/2017"
    assert row.probe_on == (NOW + 2 * backfill.PROBE).date()


async def test_a_whole_series_shorter_than_the_stored_one_replaces_nothing(env):
    """Yahoo deeper but its answer ends ten days before the stored series (a partial fetch): the stored series stays
    as it was, nothing deleted."""
    sm, redis = env
    await _only_aapl_daily(sm)
    first = datetime(2016, 1, 4, 5, tzinfo=UTC)
    alpaca = weekdays(first, adjusted)
    await _stored_short_row(sm, "AAPL", "alpaca", alpaca, first)
    before = await _series(sm)
    cut = NOW.replace(hour=0) - timedelta(days=10)
    yahoo = [b for b in weekdays(datetime(1990, 1, 2, tzinfo=UTC), adjusted) if b.ts < cut]
    router = ProvidersRouter({"alpaca": alpaca, "yahoo": yahoo})
    await backfill.backfill_pass(sm, router, NOW, calls=20, redis=redis)
    assert [c[0] for c in router.calls] == ["alpaca", "yahoo", "yahoo"]  # asked, refused
    assert await _series(sm) == before
    row = (await _rows(sm))[("AAPL", "1d")]
    assert row.provider == "alpaca" and row.status == "done" and row.cursor_ts == first
    async with sm() as s:  # today's bar (forming) is never touched by a replacement
        await store.write_bars(s, "1d", store.bar_rows("AAPL", "alpaca", [bar(NOW.replace(hour=0), "7")]))
        await s.commit()
    router.series["yahoo"] = weekdays(datetime(1990, 1, 2, tzinfo=UTC), adjusted)
    async with sm() as s:
        await s.execute(text("UPDATE price_backfill SET probe_on = :d WHERE symbol = 'AAPL' AND kind = '1d'"),
                        {"d": NOW.date()})
        await s.commit()
    await backfill.backfill_pass(sm, router, NOW, calls=20, redis=redis)
    rows = await _series(sm)
    assert rows[-1].day == NOW.date() and rows[-1].provider == "alpaca" and rows[-1].close == 7
    assert {r.provider for r in rows[:-1]} == {"yahoo"} and rows[0].day == date(1990, 1, 2)



# 06/12/2026, review: a replacement never takes raw closes over adjusted ones, never adds jumps, keeps the price
# level and every recent day; only the days whose bars change are sent again


def _legacy_aapl():
    """AAPL as the nights of 03/12 left it: Alpaca's raw closes 2016-01-04..2016-12-01 (400: before the 4:1 split),
    Yahoo's split-adjusted ones after (100): a 4x seam."""
    head = [b for b in weekdays(datetime(2016, 1, 4, 5, tzinfo=UTC), raw) if b.ts < datetime(2016, 12, 2, tzinfo=UTC)]
    body = weekdays(datetime(2016, 12, 2, tzinfo=UTC), adjusted)
    return head, body


async def _store_aapl(sm, parts, provider, first):
    async with sm() as s:
        for p, bars in parts:
            await store.write_bars(s, "1d", store.bar_rows("AAPL", p, bars))
        await s.execute(text("UPDATE price_backfill SET status = 'done', provider = :p, cursor_ts = :c, bars = 1, "
                             "note = 'storia del fornitore', probe_on = :d WHERE symbol = 'AAPL' AND kind = '1d'"),
                        {"p": provider, "c": first, "d": NOW.date()})
        await s.commit()


async def _probe_again(sm):
    async with sm() as s:
        await s.execute(text("UPDATE price_backfill SET probe_on = :d WHERE symbol = 'AAPL' AND kind = '1d'"),
                        {"d": NOW.date()})
        await s.commit()


async def test_an_alpaca_first_seam_is_never_repaired_from_alpaca(env):
    """Yahoo skipped: the seam stays (Alpaca's raw closes would put every split in as a jump), probed soon. Yahoo
    answering the walk but skipped for the whole series: nothing replaced either."""
    sm, redis = env
    await _only_aapl_daily(sm)
    head, body = _legacy_aapl()
    await _store_aapl(sm, [("alpaca", head), ("yahoo", body)], "alpaca", head[0].ts)
    before = await _series(sm)
    router = ProvidersRouter({"alpaca": weekdays(head[0].ts, raw),
                              "yahoo": weekdays(datetime(1990, 1, 2, tzinfo=UTC), adjusted)}, skip={"yahoo"})
    await backfill.backfill_pass(sm, router, NOW, calls=20, redis=redis)
    assert [c[0] for c in router.calls] == ["alpaca"]  # the walk; no whole series from Alpaca
    assert await _series(sm) == before
    assert (await _rows(sm))[("AAPL", "1d")].probe_on <= (NOW + 2 * backfill.PROBE_SOON).date()

    router.skip, router.skip_whole = set(), {"yahoo"}
    router.calls.clear()
    await _probe_again(sm)
    await backfill.backfill_pass(sm, router, NOW, calls=20, redis=redis)
    assert [c[0] for c in router.calls] == ["alpaca", "yahoo"]
    assert await _series(sm) == before
    assert (await _rows(sm))[("AAPL", "1d")].probe_on <= (NOW + 4 * backfill.PROBE_SOON).date()


async def test_a_replacement_never_takes_raw_closes_nor_adds_jumps(env):
    """A Yahoo series from 2018; Alpaca (raw) and then another provider with the split as a jump reach 2016: the
    stored series stays as it was, and the refusals back off."""
    sm, redis = env
    await _only_aapl_daily(sm)
    first = datetime(2018, 1, 2, tzinfo=UTC)
    yahoo = weekdays(first, adjusted)
    await _store_aapl(sm, [("yahoo", yahoo)], "yahoo", first)
    before = await _series(sm)
    router = ProvidersRouter({"alpaca": weekdays(datetime(2016, 1, 4, 5, tzinfo=UTC), raw), "yahoo": yahoo})
    await backfill.backfill_pass(sm, router, NOW, calls=20, redis=redis)
    assert [c[0] for c in router.calls] == ["alpaca", "yahoo"]  # Alpaca's raw series is not even asked whole
    assert await _series(sm) == before
    row = (await _rows(sm))[("AAPL", "1d")]
    assert row.provider == "yahoo" and row.empty_chunks == 1

    router.series = {"etoro": weekdays(datetime(2016, 1, 4, 5, tzinfo=UTC), raw), "yahoo": yahoo}
    router.calls.clear()
    await _probe_again(sm)
    await backfill.backfill_pass(sm, router, NOW, calls=20, redis=redis)
    assert [c[0] for c in router.calls] == ["etoro", "yahoo", "etoro"]  # asked, refused: the split as a jump
    assert await _series(sm) == before
    assert (await _rows(sm))[("AAPL", "1d")].empty_chunks == 2


async def test_a_replacement_keeps_the_price_level(env):
    """A deeper series at another scale (pence for pounds, another currency): refused."""
    sm, redis = env
    await _only_aapl_daily(sm)
    first = datetime(2016, 1, 4, 5, tzinfo=UTC)
    alpaca = weekdays(first, adjusted)
    await _store_aapl(sm, [("alpaca", alpaca)], "alpaca", first)
    before = await _series(sm)
    router = ProvidersRouter({"alpaca": alpaca,
                              "yahoo": weekdays(datetime(1990, 1, 2, tzinfo=UTC), lambda ts: 10000)})
    await backfill.backfill_pass(sm, router, NOW, calls=20, redis=redis)
    assert [c[0] for c in router.calls] == ["alpaca", "yahoo", "yahoo"]
    assert await _series(sm) == before
    row = (await _rows(sm))[("AAPL", "1d")]
    assert row.empty_chunks == 1 and row.probe_on == (NOW + 2 * backfill.PROBE).date()  # backed off


async def test_a_replacement_with_a_recent_hole_is_refused(env):
    sm, redis = env
    await _only_aapl_daily(sm)
    first = datetime(2016, 1, 4, 5, tzinfo=UTC)
    alpaca = weekdays(first, adjusted)
    await _store_aapl(sm, [("alpaca", alpaca)], "alpaca", first)
    before = await _series(sm)
    hole = NOW.replace(hour=0) - timedelta(days=60)
    yahoo = [b for b in weekdays(datetime(1990, 1, 2, tzinfo=UTC), adjusted)
             if not hole <= b.ts < hole + timedelta(days=3)]
    router = ProvidersRouter({"alpaca": alpaca, "yahoo": yahoo})
    await backfill.backfill_pass(sm, router, NOW, calls=20, redis=redis)
    assert [c[0] for c in router.calls] == ["alpaca", "yahoo", "yahoo"]
    assert await _series(sm) == before


async def test_a_replacement_sends_again_only_the_days_that_changed(env):
    sm, redis = env
    await _only_aapl_daily(sm)
    first = datetime(2016, 1, 4, 5, tzinfo=UTC)
    await _store_aapl(sm, [("alpaca", weekdays(first, raw))], "alpaca", first)
    days = {date(2015, 6, 1): "new", date(2018, 6, 1): "400 -> 100", date(2022, 6, 1): "the same"}
    async with sm() as s:
        for d in days:
            await s.execute(text("INSERT INTO storico_sends (tipo, giorno, status) VALUES ('1d', :d, 'confirmed')"),
                            {"d": d})
        await s.commit()
    router = ProvidersRouter({"alpaca": weekdays(first, raw),
                              "yahoo": weekdays(datetime(1990, 1, 2, tzinfo=UTC), adjusted)})
    await backfill.backfill_pass(sm, router, NOW, calls=20, redis=redis)
    assert {r.provider for r in await _series(sm)} == {"yahoo"}
    async with sm() as s:
        status = dict((await s.execute(text("SELECT giorno, status FROM storico_sends"))).all())
    assert status == {date(2015, 6, 1): "stale", date(2018, 6, 1): "stale", date(2022, 6, 1): "confirmed"}


async def test_probes_waiting_are_counted_whatever_their_note(env):
    sm, _ = env
    async with sm() as s:
        await backfill.seed(s, NOW)
        await s.execute(text("UPDATE price_backfill SET status = 'done', cursor_ts = :c, probe_on = :d, "
                             "note = 'storia del fornitore alpaca dal 04/01/2016'"),
                        {"c": datetime(2016, 1, 4, 5, tzinfo=UTC), "d": NOW.date()})
        await s.execute(text("UPDATE price_backfill SET probe_on = NULL WHERE kind = '1m'"))
        await s.commit()
    async with sm() as s:
        assert await backfill._probe(s, NOW, 20) == 1
        await s.execute(text("UPDATE price_backfill SET note = 'alpaca: RuntimeError' WHERE status = 'pending'"))
        assert await backfill._probe(s, NOW, 20) == 0  # one waiting already (an error replaced its note)


async def test_a_replacement_keeps_the_bars_older_than_the_target(env):
    sm, redis = env
    await _only_aapl_daily(sm)
    first = datetime(2016, 1, 4, 5, tzinfo=UTC)
    await _store_aapl(sm, [("alpaca", weekdays(first, raw))], "alpaca", first)
    old = backfill.target_of("1d", NOW) - timedelta(days=10)
    async with sm() as s:
        await store.write_bars(s, "1d", store.bar_rows("AAPL", "other", [bar(old, "100")]))
        await s.commit()
    router = ProvidersRouter({"alpaca": weekdays(first, raw),
                              "yahoo": weekdays(datetime(1990, 1, 2, tzinfo=UTC), adjusted)})
    await backfill.backfill_pass(sm, router, NOW, calls=20, redis=redis)
    rows = await _series(sm)
    assert rows[0].provider == "other" and {r.provider for r in rows[1:]} == {"yahoo"}


async def test_a_deactivated_instrument_does_not_block_the_probes(env):
    sm, _ = env
    async with sm() as s:
        await backfill.seed(s, NOW)
        await s.execute(text("UPDATE price_backfill SET status = 'done', cursor_ts = :c, probe_on = :d"),
                        {"c": datetime(2016, 1, 4, 5, tzinfo=UTC), "d": NOW.date()})
        await s.execute(text("UPDATE price_backfill SET probe_on = NULL WHERE kind = '1m'"))
        await s.execute(text("UPDATE price_backfill SET status = 'pending' WHERE symbol = 'MSFT' AND kind = '1d'"))
        await s.execute(text("UPDATE instruments SET active = false WHERE symbol = 'MSFT'"))
        await s.commit()
    async with sm() as s:
        assert await backfill._probe(s, NOW, 20) == 1  # AAPL's


async def test_minute_rows_of_a_deactivated_instrument_are_paused_not_to_do(env):
    """09/12: the catalog's liquidity check (05/12) deactivated BGB-USD, CRO-USD and WBT-USD while their minute rows
    were half way; the pass skips inactive instruments, so those rows stayed «da fare» for ever («3 serie bloccate»).
    «Salute del sistema» counts them apart (`sospesi`), out of the to-do, errors and «arrivato al»; reactivated, they
    resume where they stopped."""
    from smtrading.storico.status import storico_status

    sm, _ = env
    async with sm() as s:
        await backfill.seed(s, NOW)
        await s.execute(text("UPDATE price_backfill SET status = 'done' WHERE symbol = 'AAPL'"))
        await s.execute(text("UPDATE price_backfill SET status = 'done' WHERE symbol = 'MSFT' AND kind = '1d'"))
        await s.execute(text("UPDATE price_backfill SET cursor_ts = :c WHERE symbol = 'MSFT' AND kind = '1m'"),
                        {"c": datetime(2020, 1, 6, tzinfo=UTC)})
        await s.execute(text("UPDATE instruments SET active = false WHERE symbol = 'MSFT'"))
        await s.commit()
    async with sm() as s:
        k = (await storico_status(s, None, NOW, settings=object()))["recupero"]["1m"]
    assert (k["simboli"], k["fatti"], k["da_fare"], k["errori"], k["sospesi"]) == (2, 1, 0, 0, 1)
    assert k["fino_a"] is None and k["percentuale"] == 100.0
    async with sm() as s:
        await s.execute(text("UPDATE instruments SET active = true WHERE symbol = 'MSFT'"))
        await s.commit()
    async with sm() as s:
        k = (await storico_status(s, None, NOW, settings=object()))["recupero"]["1m"]
    assert (k["da_fare"], k["sospesi"]) == (1, 0) and k["fino_a"].startswith("2020-01-06")


async def test_liquidity_is_read_once_per_pass_for_the_minute_rows(env):
    """Revisione velocità 15/12: the liquidity of the order (average traded value of the last LIQ_DAYS daily bars,
    a full read of the year's daily partition, 130 MB) was computed again for every group of rows of the one-by-one
    loop. It changes only when daily bars are written: once per pass while only minute rows are stepped, and the
    order stays by liquidity."""
    from sqlalchemy import event

    sm, redis = env
    await streaming.untrack(redis, ["AAPL", "MSFT"], source="watchlists")  # nobody followed: by liquidity only
    async with sm() as s:
        await backfill.seed(s, NOW, set())
        await s.execute(text("UPDATE price_backfill SET status = 'done' WHERE kind = '1d'"))
        for sym, px in (("AAPL", 1), ("MSFT", 500)):
            await s.execute(text(
                "INSERT INTO bars_1d (symbol, day, ts, open, high, low, close, volume, provider) "
                "VALUES (:s, :d, :t, :p, :p, :p, :p, 1000, 'fake')"),
                {"s": sym, "d": date(2026, 12, 1), "t": datetime(2026, 12, 1, 5, tzinfo=UTC), "p": px})
        await s.commit()
    seen: list[str] = []
    event.listen(sm.kw["bind"].sync_engine, "before_cursor_execute",
                 lambda conn, cursor, stmt, params, context, many: seen.append(stmt))
    minute_calls = []

    def script(symbol, tf, start, end):
        minute_calls.append(symbol)
        return HistoryAnswer(symbol, [], "fake", False, end)  # empty chunks: the rows go on for a few steps

    await backfill.backfill_pass(sm, FakeRouter(script), NOW, calls=6, redis=redis)
    assert minute_calls[:2] == ["MSFT", "AAPL"] and len(minute_calls) == 6  # three rounds of the loop
    assert sum("avg(close" in q for q in seen) == 1
