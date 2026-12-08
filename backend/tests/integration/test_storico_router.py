"""«Storico dei prezzi» and the market-data router: what reaches the database, and the bars served from it."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text
from test_router import FakeA, FakeB, env  # noqa: F401

from smtrading.marketdata import router as router_mod
from smtrading.marketdata.types import Bar, Timeframe
from smtrading.storico import runtime, store

D = Decimal


def bar(ts, c="1.5"):
    return Bar(ts, D(1), D(2), D("0.5"), D(c), D(10))


@pytest.fixture
async def hist(env):  # noqa: F811
    router, sm = env
    rt = runtime.install(sm, process="test")
    rt.ticks.flush_s = rt.bars.flush_s = 0.01
    yield router, sm, rt
    await runtime.uninstall()


async def _flush(rt):
    await rt.ticks.flush()
    await rt.bars.flush()


async def test_accepted_quotes_are_kept_suspect_and_cached_not(hist):
    router, sm, rt = hist
    await router.get_quotes(["BTC-USD", "ETH-USD"])
    await router.get_quotes(["BTC-USD"])  # from the cache: not offered again
    await router.get_quotes(["BTC-USD"], max_age_s=0)  # the same prices: not written again
    await _flush(rt)
    async with sm() as s:
        rows = (await s.execute(text("SELECT symbol, last, provider FROM price_ticks ORDER BY symbol"))).all()
    assert [(r.symbol, r.last, r.provider) for r in rows] == [("BTC-USD", D("1.5"), "fake_a"),
                                                              ("ETH-USD", D("1.5"), "fake_a")]


async def test_daily_bars_are_kept_then_served_from_the_database(hist):
    router, sm, rt = hist
    end = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=10)
    start = end - timedelta(days=30)
    FakeA.mode = [bar(start + timedelta(days=i), c=str(i)) for i in range(30)]
    first = await router.get_bars("BTC-USD", Timeframe.d1, start, end)
    assert len(first) == 30
    await _flush(rt)
    async with sm() as s:
        assert await store.covered_until(s, "BTC-USD", "1d", start) == end
        assert len(await store.read_bars(s, "BTC-USD", "1d", start, end)) == 30
    await router._redis.flushdb()  # no cache: only the database can answer
    FakeA.calls.clear()
    again = await router.get_bars("BTC-USD", Timeframe.d1, start + timedelta(days=5), end)
    assert FakeA.calls == [] and FakeB.calls == []
    assert again == first[5:]


async def test_only_the_tail_goes_to_the_providers(hist, monkeypatch):
    router, sm, rt = hist
    now = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    monkeypatch.setattr(router_mod, "_now", lambda: now)
    start = now - timedelta(hours=3)
    async with sm() as s:  # 2 h of minute bars already stored and covered
        await store.write_bars(s, "1m", store.bar_rows("BTC-USD", "fake_a", [
            bar(start + timedelta(minutes=i), c="7") for i in range(120)]))
        await store.add_coverage(s, "BTC-USD", "1m", start, start + timedelta(hours=2))
        await s.commit()
    tail_from = start + timedelta(hours=2)
    FakeA.mode = [bar(tail_from + timedelta(minutes=i), c="9") for i in range(60)]
    seen = []
    orig = router._provider_bars

    async def spy(instr, tf, a, b, kind):
        seen.append((a, b))
        return await orig(instr, tf, a, b, kind)

    monkeypatch.setattr(router, "_provider_bars", spy)
    bars = await router.get_bars("BTC-USD", Timeframe.m1, start, now)
    assert seen == [(tail_from, now)]
    assert len(bars) == 180 and bars[0].close == D(7) and bars[-1].close == D(9)
    assert [b.ts for b in bars] == sorted({b.ts for b in bars})
    await _flush(rt)
    async with sm() as s:  # the tail extended the coverage, up to now - 20 min
        assert await store.covered_until(s, "BTC-USD", "1m", start) == now - timedelta(minutes=20)


async def test_tail_failure_is_the_error_of_before(hist, monkeypatch):
    router, sm, _rt = hist
    now = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    monkeypatch.setattr(router_mod, "_now", lambda: now)
    start = now - timedelta(hours=1)
    async with sm() as s:
        await store.add_coverage(s, "BTC-USD", "1m", start, start + timedelta(minutes=30))
        await s.commit()
    FakeA.mode = FakeB.mode = "error"
    from smtrading.common.errors import SMTError
    with pytest.raises(SMTError):
        await router.get_bars("BTC-USD", Timeframe.m1, start, now)


async def test_tick_built_bars_are_never_served(hist):
    router, sm, _rt = hist
    end = datetime(2026, 11, 1, tzinfo=UTC)
    start = end - timedelta(hours=1)
    async with sm() as s:
        await s.execute(text(
            "INSERT INTO bars_1m (symbol, ts, open, high, low, close, provider) VALUES "
            "('BTC-USD', :t, 1, 1, 1, 1, 'ticks')"), {"t": start})
        await store.add_coverage(s, "BTC-USD", "1m", start, end)
        await s.commit()
    assert await router.get_bars("BTC-USD", Timeframe.m1, start, end) == []


async def test_incomplete_answers_store_bars_without_coverage(hist):
    router, sm, rt = hist
    end = datetime(2026, 11, 1, tzinfo=UTC)
    start = end - timedelta(days=200)
    FakeA.mode = FakeB.mode = [bar(end - timedelta(days=2))]  # history starts late: not complete
    await router.get_bars("BTC-USD", Timeframe.d1, start, end)
    await _flush(rt)
    async with sm() as s:
        assert await store.covered_until(s, "BTC-USD", "1d", start) is None
        assert len(await store.read_bars(s, "BTC-USD", "1d", start, end)) == 1


async def test_without_the_history_nothing_changes(env):  # noqa: F811
    router, sm = env
    assert not runtime.active()
    end = datetime(2026, 11, 1, tzinfo=UTC)
    await router.get_bars("BTC-USD", Timeframe.d1, end - timedelta(days=5), end)
    async with sm() as s:
        assert await s.scalar(text("SELECT count(*) FROM bars_1d")) == 0


async def test_history_bars_skip_cache_and_providers_not_allowed(hist):
    router, _sm, _rt = hist
    end = datetime(2026, 11, 1, tzinfo=UTC)
    start = end - timedelta(days=3)
    FakeB.mode = [bar(start)]

    async def allow(name, budget):
        return name != "fake_a"

    ans = await router.history_bars("BTC-USD", Timeframe.d1, start, end, allow=allow)
    assert ans.provider == "fake_b" and ans.complete and ans.skipped == ["fake_a"]
    assert ans.rate_limited  # a provider was skipped: the step is tried again later
    assert FakeA.calls == []
    assert await router._redis.keys("md:bars:*") == []  # nothing cached
    FakeA.mode = FakeB.mode = "error"
    bad = await router.history_bars("BTC-USD", Timeframe.d1, start, end)
    assert bad.bars is None and set(bad.errors) == {"fake_a", "fake_b"}


async def test_history_bars_many_one_request_for_the_first_provider(hist, monkeypatch):
    """«Catalogo più grande»: the bars of many symbols in one request when the first provider of the class takes
    them (Alpaca's multi-symbol bars); only complete answers come back, with the requests made."""
    router, _sm, _rt = hist
    end = datetime(2026, 11, 1, tzinfo=UTC)
    start = end - timedelta(days=3)
    asked = []

    async def many(self, items, tf, a, b):
        asked.append([s for s, _ in items])
        return {"BTC-USD": [bar(a), bar(a + timedelta(days=1))], "ETH-USD": [bar(b - timedelta(hours=1))]}

    monkeypatch.setattr(FakeA, "bars_batch", 50, raising=False)
    monkeypatch.setattr(FakeA, "get_bars_many", many, raising=False)
    answers, requests = await router.history_bars_many(["BTC-USD", "ETH-USD"], Timeframe.d1, start, end)
    assert requests == 1 and asked == [["BTC-USD", "ETH-USD"]]
    assert set(answers) == {"BTC-USD"}  # ETH's history starts late: one by one later
    assert answers["BTC-USD"].provider == "fake_a" and answers["BTC-USD"].complete
    assert len(answers["BTC-USD"].bars) == 2 and FakeA.calls == [] and FakeB.calls == []

    async def no_a(name, budget):
        return name != "fake_a"

    # the first provider saved for later: no batch at all (the second is a one-by-one fallback)
    assert await router.history_bars_many(["BTC-USD"], Timeframe.d1, start, end, allow=no_a) == ({}, 0)
    monkeypatch.setattr(FakeA, "bars_batch", 0)
    assert await router.history_bars_many(["BTC-USD"], Timeframe.d1, start, end) == ({}, 0)
    assert len(asked) == 1


async def test_history_bars_of_one_provider_only(hist):
    """`only`: the whole daily series of a symbol from the provider the backfill chose (one provider per series)."""
    router, _sm, _rt = hist
    end = datetime(2026, 11, 1, tzinfo=UTC)
    start = end - timedelta(days=3)
    FakeA.mode = [bar(start)]
    FakeB.mode = [bar(start + timedelta(days=1))]
    ans = await router.history_bars("BTC-USD", Timeframe.d1, start, end, only="fake_b")
    assert ans.provider == "fake_b" and FakeA.calls == []


async def test_the_widest_answer_names_every_provider_skipped(hist):
    """A late start from the first provider, the second skipped for its quota: the answer says so (the backfill
    then does not take the late start as the end of the history for long)."""
    router, _sm, _rt = hist
    end = datetime(2026, 11, 1, tzinfo=UTC)
    start = end - timedelta(days=30)
    FakeA.mode = [bar(end - timedelta(days=2))]

    async def allow(name, budget):
        return name != "fake_b"

    ans = await router.history_bars("BTC-USD", Timeframe.d1, start, end, allow=allow)
    assert ans.provider == "fake_a" and not ans.complete and ans.skipped == ["fake_b"] and ans.rate_limited


async def test_history_fetches_leave_a_reserve_of_the_bucket_for_quotes(hist):
    """08/12/2026: Yahoo's 60 tokens a minute are shared by the EU quotes and the price history's fetches: a
    background fetch may not take the bucket below BACKGROUND_RESERVE of it, so the quotes keep their tokens."""
    from test_router import _update_connector

    router, sm, _rt = hist
    end = datetime(2026, 11, 1, tzinfo=UTC)
    start = end - timedelta(days=3)
    FakeA.mode = [bar(start)]
    FakeB.mode = "error"
    await _update_connector(sm, "fake_a", rate_limit_per_min=4)  # reserve: 1 token
    assert router_mod.BACKGROUND_RESERVE == 0.25
    for _ in range(3):
        ans = await router.history_bars("BTC-USD", Timeframe.d1, start, end, only="fake_a")
        assert ans.provider == "fake_a"
    ans = await router.history_bars("BTC-USD", Timeframe.d1, start, end, only="fake_a")
    assert ans.bars is None and ans.rate_limited  # the last token is the quotes'
    q = await router.get_quotes(["BTC-USD"], max_age_s=0)
    assert q["BTC-USD"].provider == "fake_a"
