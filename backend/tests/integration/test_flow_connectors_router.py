"""The market-data router records which provider really served a call (the connectors'
pulses on the «Fiume dei flussi», marketdata.served): a cache hit calls nobody, a failing
provider is recorded in error and the next one that answers ok."""

from datetime import UTC, datetime, timedelta

from redis.asyncio import Redis
from test_router import FakeA, FakeB, env  # noqa: F401  (env: the router with two fakes)

from smtrading.marketdata import served
from smtrading.marketdata.types import Timeframe

T = datetime(2031, 3, 4, 15, 0, tzinfo=UTC)


async def calls_of(redis_url):
    r = Redis.from_url(redis_url, decode_responses=True)
    try:
        return [(f["c"], f["w"], f["o"]) for _, f in await r.xrange(served.STREAM)]
    finally:
        await r.aclose()


async def test_the_router_records_the_provider_that_served(env, redis_url):  # noqa: F811
    router, _ = env  # its fixture flushed the database's Redis
    await router.get_quotes(["BTC-USD"])
    assert await calls_of(redis_url) == [("fake_a", "quote", "ok")]
    await router.get_quotes(["BTC-USD"])  # cached: no call, no pulse
    assert await calls_of(redis_url) == [("fake_a", "quote", "ok")]
    FakeA.mode = "error"
    await router.get_bars("BTC-USD", Timeframe.h1, T - timedelta(hours=5), T)
    calls = await calls_of(redis_url)
    assert calls[1:] == [("fake_a", "bars", "error"), ("fake_b", "bars", "ok")]
    assert FakeB.calls
