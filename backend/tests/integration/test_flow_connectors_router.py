"""The market-data router records which provider really served a call (the connectors'
pulses on the «Fiume dei flussi», marketdata.served, per-minute totals): a cache hit calls
nobody, a failing provider is counted in error and the next one that answers ok."""

from datetime import UTC, datetime, timedelta

from redis.asyncio import Redis
from test_router import FakeA, FakeB, env  # noqa: F401  (env: the router with two fakes)

from smtrading.flow import pulses
from smtrading.marketdata.types import Timeframe

T = datetime(2031, 3, 4, 15, 0, tzinfo=UTC)


async def calls_of(redis_url):
    r = Redis.from_url(redis_url, decode_responses=True)
    try:
        return await pulses.counted(r, pulses.CONN)
    finally:
        await r.aclose()


async def test_the_router_records_the_provider_that_served(env, redis_url):  # noqa: F811
    router, _ = env  # its fixture flushed the database's Redis
    await router.get_quotes(["BTC-USD"])
    assert await calls_of(redis_url) == [("fake_a", "quote", "ok", 1)]
    await router.get_quotes(["BTC-USD"])  # cached: no call, no pulse
    assert await calls_of(redis_url) == [("fake_a", "quote", "ok", 1)]
    FakeA.mode = "error"
    await router.get_bars("BTC-USD", Timeframe.h1, T - timedelta(hours=5), T)
    calls = await calls_of(redis_url)
    assert calls == [("fake_a", "bars", "error", 1), ("fake_a", "quote", "ok", 1), ("fake_b", "bars", "ok", 1)]
    assert FakeB.calls
