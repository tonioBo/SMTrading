import asyncio
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import ClassVar

import httpx
import pytest
import redis.asyncio as aioredis
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.common.db import make_engine
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.connectors.models import Connector, ProviderPriority
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.marketdata import serialization
from smtrading.marketdata.cache import write_quote
from smtrading.marketdata.provider import DataProvider, ProviderUnsupported
from smtrading.marketdata.registry import PROVIDERS
from smtrading.marketdata.router import MarketDataRouter, _cache_key
from smtrading.marketdata.types import (
    Bar,
    CalendarEvent,
    Capability,
    ExtendedQuote,
    InstrumentHit,
    NewsItem,
    Quote,
    ScreenFilter,
    Timeframe,
)

_TF_STEP = {Timeframe.h1: timedelta(hours=1), Timeframe.d1: timedelta(days=1)}


class _Fake(DataProvider):
    capabilities = frozenset(Capability)
    asset_classes = frozenset({AssetClass.crypto})
    # behaviour, set per test: "ok" | "error" | "unsupported" | set of symbols to return
    mode: object = "ok"
    calls: ClassVar[list] = []

    async def get_quotes(self, items):
        type(self).calls.append(("quote", [s for s, _ in items]))
        mode = type(self).mode
        if mode == "error":
            raise RuntimeError("boom")
        if mode == "unsupported":
            raise ProviderUnsupported("nope")
        if mode == "slow":
            await asyncio.sleep(5)
        if mode == "delay":
            await asyncio.sleep(0.1)
        if mode == "config":
            return {s: Quote(s, None, None, Decimal(self.config.get("px", 0)), datetime.now(UTC),
                             self.name) for s, _ in items}
        wanted = mode if isinstance(mode, set) else {s for s, _ in items}
        return {
            s: Quote(s, Decimal(1), Decimal(2), Decimal("9" if ps == "X" else "1.5"),
                     datetime.now(UTC), self.name)
            for s, ps in items
            if s in wanted
        }

    async def get_bars(self, symbol, provider_symbol, timeframe, start, end):
        type(self).calls.append(("bars", symbol))
        if type(self).mode == "error":
            raise RuntimeError("boom")
        if type(self).mode == "forming":
            now = datetime.now(UTC)
            closed = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
            return [
                Bar(ts, Decimal(1), Decimal(2), Decimal("0.5"), Decimal("1.5"), Decimal(10))
                for ts in (closed, closed + timedelta(hours=1))
            ]
        if type(self).mode == "empty":
            return []
        if isinstance(type(self).mode, list):  # these bars, whatever the range
            return list(type(self).mode)
        if isinstance(type(self).mode, timedelta):  # Kraken-like: only the last `mode` of data
            step = _TF_STEP[timeframe]
            ts, out = end - type(self).mode, []
            while ts < end:
                out.append(Bar(ts, Decimal(1), Decimal(2), Decimal("0.5"), Decimal("1.5"),
                               Decimal(10)))
                ts += step
            return out
        if isinstance(type(self).mode, datetime):  # data starts at `mode`
            return [Bar(type(self).mode, Decimal(1), Decimal(2), Decimal("0.5"), Decimal("1.5"),
                        Decimal(10))]
        return [Bar(start, Decimal(1), Decimal(2), Decimal("0.5"), Decimal("1.5"), Decimal(10))]

    async def search(self, query, limit):
        type(self).calls.append(("search", query))
        return [
            InstrumentHit("BTC-USD", "Bitcoin", AssetClass.crypto, None, "USD", self.name),
            InstrumentHit(f"{self.name.upper()}-USD", "X", AssetClass.crypto, None, "USD",
                          self.name),
        ]

    async def get_news(self, symbols, limit):
        type(self).calls.append(("news", [s for s, _ in symbols]))
        hour = 11 if self.name == "fake_a" else 12
        return [
            NewsItem("shared", datetime(2026, 1, 1, 10, tzinfo=UTC), "s", None, None, "x", ()),
            NewsItem(f"{self.name}-1", datetime(2026, 1, 1, hour, tzinfo=UTC), "h", None, None,
                     "x", tuple(s for s, _ in symbols)),
        ]

    async def get_calendar(self, symbols, start, end):
        type(self).calls.append(("calendar", [s for s, _ in symbols]))
        day = 10 if self.name == "fake_a" else 1
        return [
            CalendarEvent(s, "earnings", date(2026, 2, day), {"eps": "1.2"}) for s, _ in symbols
        ]

    async def get_fx_rate(self, base, quote):
        type(self).calls.append(("fx", base, quote))
        return Decimal("1.0850")

    async def get_fx_rate_on(self, base, quote, day):
        type(self).calls.append(("fx_on", base, quote, day))
        if type(self).mode == "unsupported":
            raise ProviderUnsupported("nope")
        return Decimal("0.9") if day.day % 2 else Decimal("0.8")

    async def screen(self, f):
        type(self).calls.append(("screen", f.limit))
        return [
            {
                "symbol": "BTC-USD",
                "market_cap": Decimal("1.5E12"),
                "ts": datetime(2026, 1, 1, tzinfo=UTC),
                "day": date(2026, 1, 1),
                "nested": {"x": Decimal("0.1"), "l": [Decimal(2), "s", 3]},
                "n": 1,
            },
            {"symbol": "BTC-USD", "dup": True},
            {"symbol": "ETH-USD", "change_pct": Decimal("-1.25")},
        ]

    def _default_symbol(self, symbol, asset_class):
        return symbol.replace("-", "")


class FakeA(_Fake):
    name = "fake_a"

    async def health_check(self):
        raise RuntimeError("down")


class FakeB(_Fake):
    name = "fake_b"

    async def health_check(self):
        return None


@pytest.fixture
async def env(fresh_db, redis_url, monkeypatch):
    monkeypatch.setenv("SMT_DATABASE_URL", fresh_db)
    monkeypatch.setenv("SMT_REDIS_URL", redis_url)
    monkeypatch.setenv("SMT_MASTER_KEY", "test-master-key")
    monkeypatch.setenv("SMT_ADMIN_EMAIL", "admin@example.com")
    monkeypatch.setenv("SMT_ADMIN_PASSWORD", "test-password")
    monkeypatch.setitem(PROVIDERS, "fake_a", FakeA)
    monkeypatch.setitem(PROVIDERS, "fake_b", FakeB)
    for cls in (FakeA, FakeB):
        monkeypatch.setattr(cls, "mode", "ok")
        monkeypatch.setattr(cls, "calls", [])
    engine = make_engine(fresh_db)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    async with sm() as s:
        # migration 0029 creates the keyless `rssnews` row on: these tests use fakes only
        # (its health check would fetch the real feeds)
        (await s.get(Connector, "rssnews")).enabled = False
        s.add_all(
            [
                Connector(name="fake_a", enabled=True),
                Connector(name="fake_b", enabled=True),
                ProviderPriority(
                    asset_class=AssetClass.crypto,
                    capability=Capability.quote,
                    providers=["unknown_x", "fake_a", "fake_b"],
                ),
                ProviderPriority(
                    asset_class=AssetClass.crypto,
                    capability=Capability.bars,
                    providers=["fake_a", "fake_b"],
                ),
                ProviderPriority(
                    asset_class=AssetClass.crypto,
                    capability=Capability.stream,
                    providers=["fake_a", "fake_b"],
                ),
                ProviderPriority(
                    asset_class=AssetClass.crypto,
                    capability=Capability.search,
                    providers=["fake_a"],
                ),
                ProviderPriority(
                    asset_class=AssetClass.us_equity,
                    capability=Capability.search,
                    providers=["fake_b", "fake_a"],
                ),
                *(
                    ProviderPriority(asset_class=ac, capability=cap, providers=ps)
                    for ac, cap, ps in (
                        (AssetClass.crypto, Capability.news, ["fake_a"]),
                        (AssetClass.us_equity, Capability.news, ["fake_b"]),
                        (AssetClass.crypto, Capability.calendar, ["fake_a"]),
                        (AssetClass.us_equity, Capability.calendar, ["fake_b"]),
                        (AssetClass.forex, Capability.fx, ["fake_a"]),
                        (AssetClass.crypto, Capability.screener, ["fake_a"]),
                    )
                ),
                Instrument(
                    symbol="AAPL", name="Apple", asset_class=AssetClass.us_equity,
                    market="us", currency="USD",
                ),
            ]
        )
        for sym, override in (("BTC-USD", None), ("ETH-USD", {"fake_b": "X"})):
            s.add(
                Instrument(
                    symbol=sym,
                    name=sym,
                    asset_class=AssetClass.crypto,
                    market="crypto",
                    currency="USD",
                    provider_symbols=override or {},
                )
            )
        await s.commit()
    redis = aioredis.from_url(redis_url, decode_responses=True)
    await redis.flushdb()
    async with httpx.AsyncClient() as http:
        yield MarketDataRouter(sm, redis, http), sm
    await redis.aclose()
    await engine.dispose()


async def _update_connector(sm, name, **fields):
    async with sm() as s:
        c = await s.get(Connector, name)
        for k, v in fields.items():
            setattr(c, k, v)
        await s.commit()


async def test_first_provider_used_and_cached(env):
    router, _ = env
    q = await router.get_quotes(["btc-usd"])
    assert q["BTC-USD"].provider == "fake_a"
    assert q["BTC-USD"].last == Decimal("1.5")
    again = await router.get_quotes(["BTC-USD"])
    assert again["BTC-USD"] == q["BTC-USD"]
    assert FakeA.calls == [("quote", ["BTC-USD"])]
    assert FakeB.calls == []

    start = datetime(2026, 1, 1, tzinfo=UTC)
    bars = await router.get_bars("BTC-USD", Timeframe.h1, start, start + timedelta(hours=3))
    bars2 = await router.get_bars("BTC-USD", Timeframe.h1, start, start + timedelta(hours=3))
    assert bars == bars2 and bars[0].close == Decimal("1.5")
    assert [c for c in FakeA.calls if c[0] == "bars"] == [("bars", "BTC-USD")]


async def test_fallback_on_error(env):
    router, _ = env
    FakeA.mode = "error"
    q = await router.get_quotes(["BTC-USD"])
    assert q["BTC-USD"].provider == "fake_b"
    assert FakeA.calls and FakeB.calls


async def test_disabled_provider_skipped(env):
    router, sm = env
    await _update_connector(sm, "fake_a", enabled=False)
    q = await router.get_quotes(["BTC-USD"])
    assert q["BTC-USD"].provider == "fake_b"
    assert FakeA.calls == []


async def test_rate_limited_provider_skipped(env):
    router, sm = env
    await _update_connector(sm, "fake_a", rate_limit_per_min=0)
    q = await router.get_quotes(["BTC-USD"])
    assert q["BTC-USD"].provider == "fake_b"
    assert FakeA.calls == []


async def test_all_fail_provider_unavailable(env):
    router, sm = env
    FakeA.mode = "error"
    await _update_connector(sm, "fake_b", rate_limit_per_min=0)
    with pytest.raises(SMTError) as ei:
        await router.get_quotes(["BTC-USD"])
    assert ei.value.code == ErrorCode.PROVIDER_UNAVAILABLE
    errors = ei.value.details["errors"]
    assert set(errors) == {"fake_a", "fake_b"}
    assert errors["fake_a"] == "RuntimeError: boom"
    assert errors["fake_b"] == "rate_limited"
    assert ei.value.details["asset_class"] == "crypto"
    assert ei.value.details["symbols"] == ["BTC-USD"]

    with pytest.raises(SMTError) as ei:
        await router.get_bars(
            "BTC-USD", Timeframe.d1, datetime(2026, 1, 1, tzinfo=UTC),
            datetime(2026, 1, 2, tzinfo=UTC),
        )
    assert ei.value.code == ErrorCode.PROVIDER_UNAVAILABLE


async def test_all_unsupported_symbol_not_found(env):
    router, _ = env
    FakeA.mode = FakeB.mode = "unsupported"
    with pytest.raises(SMTError) as ei:
        await router.get_quotes(["BTC-USD"])
    assert ei.value.code == ErrorCode.SYMBOL_NOT_FOUND


async def test_unknown_instrument_symbol_not_found(env):
    router, _ = env
    with pytest.raises(SMTError) as ei:
        await router.get_quotes(["DOGE-USD"])
    assert ei.value.code == ErrorCode.SYMBOL_NOT_FOUND
    assert FakeA.calls == []


async def test_partial_quotes_merge(env):
    router, _ = env
    FakeA.mode = {"BTC-USD"}
    q = await router.get_quotes(["BTC-USD", "ETH-USD"])
    assert q["BTC-USD"].provider == "fake_a"
    assert q["ETH-USD"].provider == "fake_b"
    # provider_symbols override is passed to fake_b
    assert q["ETH-USD"].last == Decimal(9)
    assert FakeB.calls == [("quote", ["ETH-USD"])]


async def test_poll_quotes_keeps_the_quotes_it_got_and_reports_the_rest(env):
    """A symbol no provider serves does not cost the batch its other quotes (the poller:
    08/12/2026, 50 EU symbols backed off because Yahoo's bucket refused and the fallbacks
    missed a few)."""
    router, _ = env
    FakeA.mode = {"BTC-USD"}
    FakeB.mode = set()
    with pytest.raises(SMTError):
        await router.get_quotes(["BTC-USD", "ETH-USD"], max_age_s=0)
    got, err = await router.poll_quotes(["BTC-USD", "ETH-USD"])
    assert set(got) == {"BTC-USD"} and got["BTC-USD"].provider == "fake_a"
    assert err is not None and err.code == ErrorCode.PROVIDER_UNAVAILABLE
    assert err.details["symbols"] == ["ETH-USD"]
    assert err.details["errors"] == {"fake_a": "missing: ETH-USD", "fake_b": "missing: ETH-USD"}


async def test_poll_quotes_all_served_no_error(env):
    router, _ = env
    got, err = await router.poll_quotes(["BTC-USD", "ETH-USD"])
    assert set(got) == {"BTC-USD", "ETH-USD"} and err is None


async def test_poll_quotes_leave_a_reserve_for_the_readers(env):
    """The poller is a background caller: it leaves BACKGROUND_RESERVE of a provider's
    bucket to the on-demand reads (an order's price, the live risk checks of a real
    account), which must never wait behind the quotes polling (08/12/2026: eToro's bucket
    saturated by the EU poll while a real eToro account was armed)."""
    router, sm = env
    await _update_connector(sm, "fake_a", rate_limit_per_min=4)  # reserve: 1 token
    got, _ = await router.poll_quotes(["BTC-USD", "ETH-USD"])  # 2 of 4 tokens
    assert {q.provider for q in got.values()} == {"fake_a"}
    got, _ = await router.poll_quotes(["BTC-USD", "ETH-USD"])  # 2 left: 1 is the reserve
    assert {q.provider for q in got.values()} == {"fake_b"}
    # a reader still gets fake_a's last tokens
    q = await router.get_quotes(["BTC-USD", "ETH-USD"], max_age_s=0)
    assert {x.provider for x in q.values()} == {"fake_a"}


async def test_per_symbol_fallback_gets_small_batches(env):
    """A big polled chunk (the first provider serves 100 symbols a request) leaves its
    leftovers to the fallbacks: a provider priced per symbol (no quote_batch_max) gets them
    in batches of PER_SYMBOL_QUOTE_BATCH, each admitted on its own, never the whole
    leftover set in one all-or-nothing batch (its bucket could never admit it)."""
    from smtrading.marketdata.router import PER_SYMBOL_QUOTE_BATCH

    router, sm = env
    symbols = [f"C{i:02d}-USD" for i in range(12)]
    async with sm() as s:
        s.add_all([Instrument(symbol=sym, name=sym, asset_class=AssetClass.crypto,
                              market="crypto", currency="USD") for sym in symbols])
        await s.commit()
    FakeA.mode = "error"
    got, err = await router.poll_quotes(symbols)
    assert err is None and set(got) == set(symbols)
    batches = [b for kind, b in FakeB.calls if kind == "quote"]
    assert PER_SYMBOL_QUOTE_BATCH == 5
    assert [len(b) for b in batches] == [5, 5, 2]
    # a batch-priced provider gets the leftovers in one call
    FakeB.calls.clear()
    FakeA.calls.clear()
    FakeA.mode = "error"
    FakeB.quote_batch_max = 50
    try:
        got, err = await router.poll_quotes(symbols)
    finally:
        del FakeB.quote_batch_max
    assert err is None and [len(b) for k, b in FakeB.calls if k == "quote"] == [12]


async def test_fx_same_currency_returns_one(env):
    router, _ = env
    assert await router.get_fx_rate("eur", "EUR") == Decimal(1)


async def test_stream_quote_in_redis_used(env):
    router, _ = env
    fresh = Quote("BTC-USD", Decimal(10), Decimal(11), Decimal("10.5"), datetime.now(UTC),
                  "stream")
    await write_quote(router._redis, fresh)
    q = await router.get_quotes(["BTC-USD"])
    assert q["BTC-USD"] == fresh
    assert FakeA.calls == [] and FakeB.calls == []


async def test_stale_stream_quote_refetched(env):
    router, _ = env
    old = Quote("BTC-USD", None, None, Decimal(10), datetime.now(UTC) - timedelta(seconds=30),
                "stream")
    await write_quote(router._redis, old, fetched_at=old.ts)
    q = await router.get_quotes(["BTC-USD"], max_age_s=5)
    assert q["BTC-USD"].provider == "fake_a"


async def test_search_merges_classes_without_duplicates(env):
    router, _ = env
    hits = await router.search("bit")
    # us_equity (fake_b) first, then crypto (fake_a); BTC-USD kept once
    assert [(h.symbol, h.provider) for h in hits] == [
        ("BTC-USD", "fake_b"),
        ("FAKE_B-USD", "fake_b"),
        ("FAKE_A-USD", "fake_a"),
    ]
    assert len(await router.search("bit", limit=2)) == 2


async def test_provider_for_stream_and_health(env):
    router, sm = env
    await _update_connector(sm, "fake_a", enabled=False)
    p = await router.provider_for_stream(AssetClass.crypto)
    assert isinstance(p, FakeB)
    assert await router.provider_for_stream(AssetClass.forex) is None
    await _update_connector(sm, "fake_a", enabled=True)
    assert await router.check_health() == {"fake_a": False, "fake_b": True}
    async with sm() as s:
        a, b = await s.get(Connector, "fake_a"), await s.get(Connector, "fake_b")
        assert (a.health_status, a.last_error) == ("error", "RuntimeError: down")
        assert (b.health_status, b.last_error) == ("ok", None)


async def test_bad_args_invalid(env):
    router, _ = env
    with pytest.raises(SMTError) as ei:
        await router.get_bars(
            "BTC-USD", Timeframe.d1, datetime(2026, 1, 2, tzinfo=UTC),
            datetime(2026, 1, 1, tzinfo=UTC),
        )
    assert ei.value.code == ErrorCode.INVALID_ORDER


async def test_timeout_falls_back(env, monkeypatch):
    import smtrading.marketdata.router as router_mod

    router, _ = env
    monkeypatch.setattr(router_mod, "PROVIDER_TIMEOUT_S", 0.05)
    monkeypatch.setattr(router_mod, "QUOTE_TIMEOUT_PER_ITEM_S", 0.05)
    FakeA.mode = "slow"
    q = await router.get_quotes(["BTC-USD"])
    assert q["BTC-USD"].provider == "fake_b"


async def test_provider_instances_rebuilt_after_60s(env):
    from smtrading.connectors.service import update_connector

    router, sm = env
    now = [1000.0]
    router._clock = lambda: now[0]
    FakeA.mode = "config"
    assert (await router.get_quotes(["BTC-USD"], max_age_s=0))["BTC-USD"].last == 0
    async with sm() as s:
        await update_connector(s, "fake_a", config={"px": "7"})
        await s.commit()
    now[0] += 30
    assert (await router.get_quotes(["BTC-USD"], max_age_s=0))["BTC-USD"].last == 0
    now[0] += 31
    assert (await router.get_quotes(["BTC-USD"], max_age_s=0))["BTC-USD"].last == 7


async def test_bad_config_skipped_and_reported_by_health(env):
    router, sm = env
    await _update_connector(sm, "fake_a", config_encrypted=b"not-a-valid-ciphertext")
    q = await router.get_quotes(["BTC-USD"])
    assert q["BTC-USD"].provider == "fake_b"
    assert FakeA.calls == []
    assert await router.check_health() == {"fake_a": False, "fake_b": True}
    async with sm() as s:
        a = await s.get(Connector, "fake_a")
        assert a.health_status == "error" and a.last_error


async def test_constructor_error_recorded_and_falls_back(env, monkeypatch):
    router, _ = env

    def broken_init(self, config, http):
        raise ValueError("bad key")

    monkeypatch.setattr(FakeA, "__init__", broken_init)
    FakeB.mode = "error"
    with pytest.raises(SMTError) as ei:
        await router.get_quotes(["BTC-USD"])
    assert ei.value.details["errors"] == {
        "fake_a": "ValueError: bad key", "fake_b": "RuntimeError: boom",
    }
    FakeB.mode = "ok"
    assert (await router.get_quotes(["BTC-USD"]))["BTC-USD"].provider == "fake_b"


async def test_offhours_quote_fresh_by_fetched_at(env):
    router, _ = env
    old = Quote("BTC-USD", None, None, Decimal(10), datetime.now(UTC) - timedelta(hours=3),
                "stream")
    await write_quote(router._redis, old, fetched_at=datetime.now(UTC) - timedelta(seconds=2))
    assert (await router.get_quotes(["BTC-USD"]))["BTC-USD"] == old
    assert FakeA.calls == []
    # max_age_s=0 always forces a refresh
    assert (await router.get_quotes(["BTC-USD"], max_age_s=0))["BTC-USD"].provider == "fake_a"


async def test_concurrent_quotes_single_flight(env):
    router, _ = env
    FakeA.mode = "delay"
    results = await asyncio.gather(*(router.get_quotes(["BTC-USD"]) for _ in range(10)))
    assert len(FakeA.calls) == 1
    assert len({r["BTC-USD"] for r in results}) == 1


async def test_no_enabled_provider_reason(env):
    router, sm = env
    await _update_connector(sm, "fake_a", enabled=False)
    await _update_connector(sm, "fake_b", enabled=False)
    with pytest.raises(SMTError) as ei:
        await router.get_quotes(["BTC-USD"])
    assert ei.value.code == ErrorCode.PROVIDER_UNAVAILABLE
    assert ei.value.details["reason"] == "no_enabled_provider"


async def test_screen_cache_roundtrip(env):
    router, _ = env
    f = ScreenFilter(asset_class=AssetClass.crypto, limit=5)
    first = await router.screen(f)
    second = await router.screen(f)
    assert first == second
    assert [r["symbol"] for r in second] == ["BTC-USD", "ETH-USD"]
    row = second[0]
    assert row["market_cap"] == Decimal("1.5E12") and isinstance(row["market_cap"], Decimal)
    assert row["ts"] == datetime(2026, 1, 1, tzinfo=UTC)
    assert row["day"] == date(2026, 1, 1)
    assert row["nested"] == {"x": Decimal("0.1"), "l": [Decimal(2), "s", 3]}
    assert second[1]["change_pct"] == Decimal("-1.25")
    assert [c for c in FakeA.calls if c[0] == "screen"] == [("screen", 5)]


async def test_news_merge_dedupe_sort_and_cache(env):
    router, _ = env
    first = await router.get_news(["BTC-USD", "AAPL"])
    second = await router.get_news(["AAPL", "BTC-USD"])
    assert [n.id for n in first] == ["fake_b-1", "fake_a-1", "shared"]
    assert second == first
    assert FakeA.calls == [("news", ["BTC-USD"])]
    assert FakeB.calls == [("news", ["AAPL"])]
    assert [n.id for n in await router.get_news(["BTC-USD", "AAPL"], limit=1)] == ["fake_b-1"]


async def test_calendar_sorted_and_cached(env):
    router, _ = env
    args = (["BTC-USD", "AAPL"], date(2026, 2, 1), date(2026, 3, 1))
    first = await router.get_calendar(*args)
    assert [(e.symbol, e.date) for e in first] == [
        ("AAPL", date(2026, 2, 1)), ("BTC-USD", date(2026, 2, 10)),
    ]
    assert await router.get_calendar(*args) == first
    assert len(FakeA.calls) == len(FakeB.calls) == 1


async def test_fx_cached(env):
    router, _ = env
    assert await router.get_fx_rate("eur", "usd") == Decimal("1.0850")
    assert await router.get_fx_rate("EUR", "USD") == Decimal("1.0850")
    assert FakeA.calls == [("fx", "EUR", "USD")]


async def test_dated_fx_cached_per_day(env):
    router, _ = env
    assert await router.get_fx_rate_on("usd", "eur", date(2027, 3, 5)) == Decimal("0.9")
    assert await router.get_fx_rate_on("USD", "EUR", date(2027, 3, 5)) == Decimal("0.9")
    assert await router.get_fx_rate_on("USD", "EUR", date(2027, 3, 4)) == Decimal("0.8")
    assert await router.get_fx_rate_on("EUR", "EUR", date(2027, 3, 4)) == Decimal(1)
    assert FakeA.calls == [("fx_on", "USD", "EUR", date(2027, 3, 5)),
                           ("fx_on", "USD", "EUR", date(2027, 3, 4))]


async def test_forming_bar_dropped_and_cache_stores_filtered(env):
    router, _ = env
    FakeA.mode = "forming"
    end = datetime.now(UTC)
    start = end - timedelta(hours=2)
    bars = await router.get_bars("BTC-USD", Timeframe.h1, start, end)
    closed = end.replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
    assert [b.ts for b in bars] == [closed]
    assert await router.get_bars("BTC-USD", Timeframe.h1, start, end) == bars
    assert [c for c in FakeA.calls if c[0] == "bars"] == [("bars", "BTC-USD")]


# ---------------------------------------------------------------- final-review fixes


async def test_provider_answer_missing_symbols_recorded_as_error(env):
    router, _ = env
    FakeA.mode = {"BTC-USD"}  # answers, but without ETH-USD
    FakeB.mode = "error"
    with pytest.raises(SMTError) as ei:
        await router.get_quotes(["BTC-USD", "ETH-USD"])
    assert ei.value.code == ErrorCode.PROVIDER_UNAVAILABLE
    assert ei.value.details["errors"] == {
        "fake_a": "missing: ETH-USD", "fake_b": "RuntimeError: boom",
    }
    assert ei.value.details["symbols"] == ["ETH-USD"]
    # next provider tried with only the missing symbol
    assert FakeB.calls == [("quote", ["ETH-USD"])]


async def test_total_yahoo_outage_is_provider_unavailable(env, monkeypatch):
    import smtrading.marketdata.providers.yahoo as yahoo_mod

    class DownYF:
        def batch_quote(self, syms, fields=None):
            raise RuntimeError("yahoo down")

    monkeypatch.setattr(yahoo_mod, "_YF", DownYF)
    router, sm = env
    async with sm() as s:
        s.add(Connector(name="yahoo", enabled=True))
        s.add(ProviderPriority(asset_class=AssetClass.us_equity, capability=Capability.quote,
                               providers=["yahoo"]))
        await s.commit()
    with pytest.raises(SMTError) as ei:
        await router.get_quotes(["AAPL"])
    assert ei.value.code == ErrorCode.PROVIDER_UNAVAILABLE
    assert ei.value.details["errors"] == {"yahoo": "RuntimeError: yahoo down"}


async def test_batch_quote_costs_one_token_per_symbol(env):
    router, sm = env
    await _update_connector(sm, "fake_a", rate_limit_per_min=3)
    first = await router.get_quotes(["BTC-USD", "ETH-USD"], max_age_s=0)
    assert {q.provider for q in first.values()} == {"fake_a"}
    # 1 token left: a 2-symbol batch no longer fits and falls through to fake_b
    second = await router.get_quotes(["BTC-USD", "ETH-USD"], max_age_s=0)
    assert {q.provider for q in second.values()} == {"fake_b"}
    assert FakeA.calls == [("quote", ["BTC-USD", "ETH-USD"])]


async def test_quote_timeout_scales_with_batch(env, monkeypatch):
    import smtrading.marketdata.router as router_mod

    router, _ = env
    seen: list[float] = []
    real = asyncio.wait_for

    async def spy(aw, timeout):
        if getattr(aw, "__qualname__", "").startswith("_Fake."):  # provider calls only
            seen.append(timeout)
        return await real(aw, timeout)

    monkeypatch.setattr(router_mod.asyncio, "wait_for", spy)
    await router.get_quotes(["BTC-USD"], max_age_s=0)
    await router.get_quotes(["BTC-USD", "ETH-USD"], max_age_s=0)
    await router.get_fx_rate("EUR", "USD")
    assert seen == [10, 10, 10]
    monkeypatch.setattr(router_mod, "PROVIDER_TIMEOUT_S", 1)
    seen.clear()
    await router.get_quotes(["BTC-USD", "ETH-USD"], max_age_s=0)
    assert seen == [4]  # 2 symbols x QUOTE_TIMEOUT_PER_ITEM_S
    assert router_mod._batch_timeout(1) == 2 and router_mod._batch_timeout(7) == 14


async def test_calendar_timeout_scales_with_group(env, monkeypatch):
    """Yahoo asks one symbol at a time: a calendar call of n symbols gets
    max(PROVIDER_TIMEOUT_S, CALENDAR_TIMEOUT_PER_SYMBOL_S * n), the other capabilities keep
    theirs (the 07/12 failure: 23 EU symbols cut at 10 s)."""
    import smtrading.marketdata.router as router_mod

    router, _ = env
    seen: list[tuple[str, float]] = []
    real = asyncio.wait_for

    async def spy(aw, timeout):
        name = getattr(aw, "__qualname__", "")
        if name.startswith(("_Fake.", "MarketDataRouter._provider_")):  # provider calls only
            seen.append((name.split(".")[1], timeout))
        return await real(aw, timeout)

    monkeypatch.setattr(router_mod.asyncio, "wait_for", spy)
    monkeypatch.setattr(router_mod, "PROVIDER_TIMEOUT_S", 1)
    monkeypatch.setattr(router_mod, "CALENDAR_TIMEOUT_PER_SYMBOL_S", 3)
    await router.get_calendar(["BTC-USD", "ETH-USD"], date(2026, 2, 1), date(2026, 3, 1))
    await router.get_calendar(["BTC-USD"], date(2026, 2, 2), date(2026, 3, 1))
    await router.get_news(["BTC-USD", "ETH-USD"], 5)
    await router.get_fx_rate("EUR", "USD")
    assert seen == [
        ("_provider_calendar", 6),  # 2 symbols x 3 s
        ("_provider_calendar", 3),
        ("_provider_news", 1),
        ("get_fx_rate", 1),
    ]


async def test_rate_limiter_redis_error_fails_open(env, monkeypatch, caplog):
    import logging

    import smtrading.marketdata.router as router_mod

    async def broken(*args, **kwargs):
        raise ConnectionError("redis down")

    monkeypatch.setattr(router_mod, "acquire", broken)
    router, _ = env
    with caplog.at_level(logging.WARNING, logger="smtrading.marketdata.router"):
        q = await router.get_quotes(["BTC-USD"])
    assert q["BTC-USD"].provider == "fake_a"
    assert any("rate limiter unavailable" in r.getMessage() for r in caplog.records)


async def test_calendar_skips_class_without_provider(env):
    from sqlalchemy import delete

    router, sm = env
    async with sm() as s:
        await s.execute(
            delete(ProviderPriority).where(
                ProviderPriority.asset_class == AssetClass.crypto,
                ProviderPriority.capability == Capability.calendar,
            )
        )
        await s.commit()
    events = await router.get_calendar(["AAPL", "BTC-USD"], date(2026, 2, 1), date(2026, 3, 1))
    assert [(e.symbol, e.date) for e in events] == [("AAPL", date(2026, 2, 1))]


async def _add_eurusd(sm):
    async with sm() as s:
        s.add(Instrument(symbol="EURUSD", name="EUR/USD", asset_class=AssetClass.forex,
                         market="FX", currency="USD"))
        await s.commit()


async def test_news_skips_class_without_provider(env):
    router, sm = env
    await _add_eurusd(sm)  # no forex news priority configured
    news = await router.get_news(["EURUSD", "AAPL"])
    assert [n.id for n in news] == ["fake_b-1", "shared"]
    assert FakeB.calls == [("news", ["AAPL"])]


async def test_news_real_failure_still_raises(env, monkeypatch):
    router, sm = env
    await _add_eurusd(sm)

    async def boom(self, symbols, limit):
        raise RuntimeError("news down")

    monkeypatch.setattr(FakeB, "get_news", boom)
    with pytest.raises(SMTError) as ei:
        await router.get_news(["EURUSD", "AAPL"])
    assert ei.value.code == ErrorCode.PROVIDER_UNAVAILABLE
    assert ei.value.details["errors"] == {"fake_b": "RuntimeError: news down"}


async def test_single_class_without_provider_still_raises(env):
    router, sm = env
    await _add_eurusd(sm)  # no forex quote priority configured
    with pytest.raises(SMTError) as ei:
        await router.get_quotes(["EURUSD"])
    assert ei.value.details["reason"] == "no_enabled_provider"


async def test_bars_range_floored_so_close_requests_share_cache(env):
    router, _ = env
    start = datetime(2026, 1, 1, 10, 0, 7, tzinfo=UTC)
    end = datetime(2026, 1, 1, 12, 0, 10, tzinfo=UTC)
    a = await router.get_bars("BTC-USD", Timeframe.m1, start, end)
    b = await router.get_bars("BTC-USD", Timeframe.m1, start + timedelta(seconds=1),
                              end + timedelta(seconds=1))
    assert a == b and a[0].ts == datetime(2026, 1, 1, 10, 0, tzinfo=UTC)
    # daily bars floor to the hour (min(timeframe, 1h))
    await router.get_bars("BTC-USD", Timeframe.d1, start, end)
    await router.get_bars("BTC-USD", Timeframe.d1, start + timedelta(minutes=30),
                          end + timedelta(minutes=30))
    assert [c for c in FakeA.calls if c[0] == "bars"] == [("bars", "BTC-USD")] * 2
    # a range inside one step cannot contain a bar start: no provider call
    assert await router.get_bars("BTC-USD", Timeframe.m1, start, start + timedelta(seconds=30)) == []
    assert len([c for c in FakeA.calls if c[0] == "bars"]) == 2


def test_router_import_registers_providers():
    import subprocess
    import sys

    code = (
        "import smtrading.marketdata.router\n"
        "from smtrading.marketdata.registry import PROVIDERS\n"
        "print(','.join(sorted(PROVIDERS)))\n"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         check=True)
    expected = {"yahoo", "kraken", "binance", "coingecko", "frankfurter", "alpaca", "finnhub",
                "twelvedata", "revolutx", "etoro", "rssnews", "alpaca_options"}
    assert set(out.stdout.strip().split(",")) == expected


def test_describe_redacts_secrets():
    from smtrading.marketdata.router import _describe

    e = httpx.HTTPStatusError(
        "Client error '429' for url 'https://finnhub.io/api/v1/quote?symbol=A&token=abc'",
        request=httpx.Request("GET", "https://finnhub.io/api/v1/quote?token=abc"),
        response=httpx.Response(429),
    )
    out = _describe(e)
    assert "abc" not in out and "https://finnhub.io/api/v1/quote?<redacted>" in out
    assert "abc" not in _describe(RuntimeError("bad token=abc&x=1 and apikey=zzz key=q"))
    assert "zzz" not in _describe(RuntimeError("apikey=zzz")) and _describe(RuntimeError("ok")) == "RuntimeError: ok"


async def test_probe_quote_without_instrument(env):
    router, _ = env
    q = await router.probe_quote("doge-usd", AssetClass.crypto)
    assert q.symbol == "DOGE-USD" and q.provider == "fake_a"
    assert FakeA.calls == [("quote", ["DOGE-USD"])]
    with pytest.raises(SMTError):  # still unknown to the catalog
        await router.get_quotes(["DOGE-USD"])


async def test_etoro_first_then_next_source_when_quota_exhausted(env):
    """Plan 9 Task 14: with `etoro` on and first, a quote comes from eToro (the fake eToro
    server, never the real host); once its quota is exhausted the router uses the next
    source at once (the provider never waits)."""
    from smtrading.brokers.live.fake import FakeLiveBroker
    from smtrading.connectors.service import update_connector

    _, sm = env
    async with sm() as s:  # the row is born off (migration 0028)
        assert (await s.get(Connector, "etoro")).enabled is False
        await update_connector(s, "etoro", enabled=True, config={
            "api_key": "CANARYAPIKEY0001", "user_key": "CANARYUSERKEY-do-not-use"})
        row = await s.get(ProviderPriority, (AssetClass.crypto, Capability.quote))
        row.providers = ["etoro", "fake_a"]
        s.add(ProviderPriority(asset_class=AssetClass.us_equity, capability=Capability.quote,
                               providers=["etoro"]))
        await s.commit()

    fake = FakeLiveBroker(price=Decimal("250.5"))
    redis = env[0]._redis
    async with httpx.AsyncClient(transport=fake.transport()) as http:
        router = MarketDataRouter(sm, redis, http)
        q = await router.get_quotes(["AAPL", "BTC-USD"])
        assert q["AAPL"].provider == "etoro" and q["AAPL"].last == Decimal("250.5")
        assert q["BTC-USD"].provider == "etoro"
        assert FakeA.calls == []

        fake.market_data_remaining = 0  # the next answer exhausts the quota
        await redis.flushdb()
        await router.get_quotes(["BTC-USD"])
        calls = len(fake.calls)
        await redis.flushdb()
        q = await router.get_quotes(["BTC-USD"])
        assert q["BTC-USD"].provider == "fake_a"
        assert len(fake.calls) == calls  # eToro was skipped without a request


# ---------------------------------------------------------------- bars range coverage


def _bar_calls(cls):
    return [c for c in cls.calls if c[0] == "bars"]


async def test_bars_partial_coverage_falls_back_to_widest_provider(env):
    """Kraken-like source (only the last 720 candles) vs a full one: the full one wins and
    is what gets cached."""
    router, _ = env
    FakeA.mode = timedelta(days=720)
    start = datetime(2020, 1, 1, tzinfo=UTC)
    end = datetime(2026, 1, 1, tzinfo=UTC)
    bars = await router.get_bars("BTC-USD", Timeframe.d1, start, end)
    assert bars[0].ts == start
    assert len(_bar_calls(FakeA)) == 1 and len(_bar_calls(FakeB)) == 1
    assert await router.get_bars("BTC-USD", Timeframe.d1, start, end) == bars
    assert len(_bar_calls(FakeA)) == 1 and len(_bar_calls(FakeB)) == 1


async def test_bars_covered_range_never_calls_next_provider(env):
    router, _ = env
    FakeA.mode = timedelta(days=720)
    end = datetime(2026, 1, 1, tzinfo=UTC)
    bars = await router.get_bars("BTC-USD", Timeframe.d1, end - timedelta(days=300), end)
    assert len(bars) == 720  # the fake ignores start: covers it
    assert len(_bar_calls(FakeA)) == 1 and _bar_calls(FakeB) == []


async def test_bars_partial_kept_when_next_is_narrower_or_fails(env):
    router, _ = env
    end = datetime(2026, 1, 1, tzinfo=UTC)
    start = datetime(2020, 1, 1, tzinfo=UTC)
    FakeA.mode = timedelta(days=720)
    FakeB.mode = timedelta(days=100)
    bars = await router.get_bars("BTC-USD", Timeframe.d1, start, end)
    assert bars[0].ts == end - timedelta(days=720)
    FakeB.mode = "error"
    bars = await router.get_bars("BTC-USD", Timeframe.d1, start, end - timedelta(days=1))
    assert bars[0].ts == end - timedelta(days=721)


async def test_bars_same_coverage_tie_keeps_earlier_provider(env):
    router, _ = env
    end = datetime(2026, 1, 1, tzinfo=UTC)
    FakeA.mode = FakeB.mode = timedelta(days=720)
    await router.get_bars("BTC-USD", Timeframe.d1, datetime(2020, 1, 1, tzinfo=UTC), end)
    assert len(_bar_calls(FakeB)) == 1
    FakeA.calls.clear()
    FakeB.calls.clear()
    # empty from the first provider over a long range: the next one is tried and wins
    FakeA.mode = "empty"
    FakeB.mode = "ok"
    bars = await router.get_bars("BTC-USD", Timeframe.h1, end - timedelta(days=30), end)
    assert bars and len(_bar_calls(FakeB)) == 1


async def test_bars_crypto_tolerance_is_two_intervals(env):
    router, _ = env
    start = datetime(2026, 1, 1, tzinfo=UTC)
    end = start + timedelta(days=5)
    FakeA.mode = start + timedelta(hours=2)  # 2 h1 intervals late: still covered
    await router.get_bars("BTC-USD", Timeframe.h1, start, end)
    assert _bar_calls(FakeB) == []
    FakeA.mode = start + timedelta(hours=3)  # 3 intervals late: next provider tried
    await router.get_bars("BTC-USD", Timeframe.h1, start, end + timedelta(hours=1))
    assert len(_bar_calls(FakeB)) == 1


async def test_bars_equity_weekend_gap_is_covered(env):
    router, sm = env
    async with sm() as s:
        s.add(ProviderPriority(asset_class=AssetClass.us_equity, capability=Capability.bars,
                               providers=["fake_a", "fake_b"]))
        await s.commit()
    saturday = datetime(2026, 1, 3, tzinfo=UTC)
    # first bar Monday 14:30 UTC (Friday was not a holiday, but the window must also absorb one)
    FakeA.mode = datetime(2026, 1, 5, 14, 30, tzinfo=UTC)
    await router.get_bars("AAPL", Timeframe.h1, saturday, saturday + timedelta(days=10))
    assert _bar_calls(FakeB) == []
    # an empty weekend-only range is a plausible answer: no fallback either
    FakeA.mode = "empty"
    assert await router.get_bars("AAPL", Timeframe.h1, saturday, saturday + timedelta(days=2)) == []
    assert _bar_calls(FakeB) == []
    # but a month that starts weeks late is not
    FakeA.mode = datetime(2026, 1, 25, 14, 30, tzinfo=UTC)
    await router.get_bars("AAPL", Timeframe.h1, saturday, saturday + timedelta(days=30))
    assert len(_bar_calls(FakeB)) == 1


async def test_news_empty_falls_through_to_next_provider(env, monkeypatch):
    """An empty news answer is not final: the next provider in priority is asked; if every
    provider is empty the answer is simply empty (never an error)."""
    router, sm = env
    async with sm() as s:
        row = await s.get(ProviderPriority, (AssetClass.crypto, Capability.news))
        row.providers = ["fake_b", "fake_a"]
        await s.commit()

    async def empty(self, symbols, limit):
        type(self).calls.append(("news", [s for s, _ in symbols]))
        return []

    monkeypatch.setattr(FakeB, "get_news", empty)
    news = await router.get_news(["BTC-USD"])
    assert {n.id for n in news} == {"shared", "fake_a-1"}
    assert FakeB.calls == [("news", ["BTC-USD"])] and FakeA.calls == [("news", ["BTC-USD"])]

    monkeypatch.setattr(FakeA, "get_news", empty)
    assert await router.get_news(["ETH-USD"]) == []


async def _add_qqq(sm) -> None:
    async with sm() as s:
        s.add(Instrument(symbol="QQQ", name="Invesco QQQ Trust", asset_class=AssetClass.us_equity,
                         market="us", currency="USD"))
        row = await s.get(ProviderPriority, (AssetClass.us_equity, Capability.news))
        row.providers = ["fake_b", "fake_a"]
        await s.commit()


# shaped like Alpaca's real answer for symbols=QQQ (fiscal.ai, 2026-11-07): the Canadian
# Questcorp Mining (CSE: QQQ) tagged with the bare ticker of the Invesco QQQ ETF
_QUESTCORP = NewsItem(
    "116605848", datetime(2026, 11, 7, 14, 4, 43, tzinfo=UTC),
    "Questcorp Mining and Riverside Resources Commence Phase 2B Exploration at La Union Project",
    "Questcorp Mining Inc. and its joint venture partner, Riverside Resources Inc., have "
    "initiated the Phase 2B exploration program at the La Union Project in Sonora, Mexico.",
    "https://www.globenewswire.com/news-release/2026/11/06/3397381/0/en/x.html",
    "fiscal.ai", ("QQQ",),
)
_QQQ_ETF = NewsItem(
    "116700001", datetime(2026, 11, 18, 22, 43, tzinfo=UTC),
    "Invesco QQQ Is 14% Below Its October Record", None, None, "fiscal.ai", ("QQQ",),
)


async def test_news_unverified_tags_need_the_instrument_in_the_text(env, monkeypatch):
    """A feed whose tags carry no exchange (Alpaca) keeps an item for a symbol only when the
    text names that instrument: the Questcorp Mining item tagged "QQQ" is dropped, the
    Invesco QQQ one stays; the other providers' tags are trusted as they are."""
    router, sm = env
    await _add_qqq(sm)

    async def tagged(self, symbols, limit):
        type(self).calls.append(("news", [s for s, _ in symbols]))
        return [_QUESTCORP, _QQQ_ETF]

    monkeypatch.setattr(FakeB, "get_news", tagged)
    monkeypatch.setattr(FakeB, "news_tags_unverified", True)
    assert [n.id for n in await router.get_news(["QQQ"])] == [_QQQ_ETF.id]

    monkeypatch.setattr(FakeB, "news_tags_unverified", False)
    await router._redis.flushdb()
    assert [n.id for n in await router.get_news(["QQQ"])] == [_QQQ_ETF.id, _QUESTCORP.id]


async def test_news_only_foreign_items_fall_through_to_next_provider(env, monkeypatch):
    """When every item of an unverified feed is about another company with the same bare
    ticker, the answer counts as empty and the next provider (real QQQ news) is asked."""
    router, sm = env
    await _add_qqq(sm)

    async def foreign(self, symbols, limit):
        type(self).calls.append(("news", [s for s, _ in symbols]))
        return [_QUESTCORP]

    monkeypatch.setattr(FakeB, "get_news", foreign)
    monkeypatch.setattr(FakeB, "news_tags_unverified", True)
    news = await router.get_news(["QQQ"])
    assert _QUESTCORP.id not in {n.id for n in news}
    assert "fake_a-1" in {n.id for n in news}
    assert FakeB.calls == [("news", ["QQQ"])] and FakeA.calls == [("news", ["QQQ"])]


async def test_news_cache_from_before_the_relevance_check_is_not_served(env, monkeypatch):
    """Answers cached before the check (wrong Questcorp tag inside) live under the old key:
    they are never read again, the provider is asked and its answer filtered."""
    router, sm = env
    await _add_qqq(sm)
    old_key = _cache_key(Capability.news, {"asset_class": AssetClass.us_equity,
                                           "symbols": ["QQQ"], "limit": 20})
    await router._redis.set(old_key, serialization.dumps([_QUESTCORP]), ex=300)

    async def tagged(self, symbols, limit):
        type(self).calls.append(("news", [s for s, _ in symbols]))
        return [_QUESTCORP, _QQQ_ETF]

    monkeypatch.setattr(FakeB, "get_news", tagged)
    monkeypatch.setattr(FakeB, "news_tags_unverified", True)
    assert [n.id for n in await router.get_news(["QQQ"])] == [_QQQ_ETF.id]
    assert FakeB.calls == [("news", ["QQQ"])]


async def test_daily_bar_closed_after_the_session_and_cache_follows(env, monkeypatch):
    """A US daily bar is closed once NYSE has closed (not at midnight UTC): fetched at
    21:00 Rome today's bar is missing, at 22:15 Rome it is there; the 21:00 cache entry
    expires at the close (+ grace), so the same range is fetched again then."""
    import smtrading.marketdata.router as router_mod

    router, sm = env
    async with sm() as s:
        s.add(Instrument(symbol="ZZUS", name="ZZ", asset_class=AssetClass.us_equity,
                         market="NYSE", currency="USD"))
        s.add(ProviderPriority(asset_class=AssetClass.us_equity, capability=Capability.bars,
                               providers=["fake_a"]))
        await s.commit()
    days = [datetime(2026, 11, d, tzinfo=UTC) for d in (12, 13, 16, 17)]
    FakeA.mode = [Bar(d, Decimal(1), Decimal(2), Decimal(1), Decimal(1), Decimal(1))
                  for d in days]
    start, end = datetime(2026, 11, 1, tzinfo=UTC), datetime(2026, 11, 18, tzinfo=UTC)

    monkeypatch.setattr(router_mod, "_now", lambda: datetime(2026, 11, 17, 20, 0, tzinfo=UTC))
    bars = await router.get_bars("ZZUS", Timeframe.d1, start, end)
    assert [b.ts for b in bars] == days[:3]  # 21:00 Rome: the session is still open
    redis = router._redis
    [key] = [k async for k in redis.scan_iter("md:bars:*")]
    assert 0 < await redis.ttl(key) <= 70 * 60  # until 21:10 UTC, not the 6 h default

    await redis.delete(key)  # the entry has expired by 22:15 Rome
    monkeypatch.setattr(router_mod, "_now", lambda: datetime(2026, 11, 17, 21, 15, tzinfo=UTC))
    bars = await router.get_bars("ZZUS", Timeframe.d1, start, end)
    assert [b.ts for b in bars] == days  # 22:15 Rome: today's bar is closed
    assert len(_bar_calls(FakeA)) == 2


async def test_daily_bars_before_the_calendar_window_are_served(env):
    """NYSE's calendar starts 2006-11-16: a range spanning 2005-2007 (a backtest) is
    served, the bars before the window by the duration rule, not PROVIDER_UNAVAILABLE."""
    router, sm = env
    async with sm() as s:
        s.add(Instrument(symbol="ZZOLD", name="ZZ", asset_class=AssetClass.us_equity,
                         market="NYSE", currency="USD"))
        s.add(ProviderPriority(asset_class=AssetClass.us_equity, capability=Capability.bars,
                               providers=["fake_a"]))
        await s.commit()
    days = [datetime(2000, 1, 3, tzinfo=UTC), datetime(2005, 6, 1, tzinfo=UTC),
            datetime(2006, 11, 15, tzinfo=UTC), datetime(2006, 11, 16, tzinfo=UTC),
            datetime(2007, 6, 1, tzinfo=UTC)]
    FakeA.mode = [Bar(d, Decimal(1), Decimal(2), Decimal(1), Decimal(1), Decimal(1))
                  for d in days]
    bars = await router.get_bars("ZZOLD", Timeframe.d1, datetime(1999, 12, 1, tzinfo=UTC),
                                 datetime(2007, 12, 31, tzinfo=UTC))
    assert [b.ts for b in bars] == days


async def test_crypto_daily_bar_keeps_the_midnight_rule(env, monkeypatch):
    import smtrading.marketdata.router as router_mod

    router, _ = env
    days = [datetime(2026, 11, d, tzinfo=UTC) for d in (16, 17)]
    FakeA.mode = FakeB.mode = [Bar(d, Decimal(1), Decimal(2), Decimal(1), Decimal(1), Decimal(1))
                  for d in days]
    monkeypatch.setattr(router_mod, "_now", lambda: datetime(2026, 11, 17, 23, 0, tzinfo=UTC))
    bars = await router.get_bars("BTC-USD", Timeframe.d1, datetime(2026, 11, 1, tzinfo=UTC),
                                 datetime(2026, 11, 18, tzinfo=UTC))
    assert [b.ts for b in bars] == days[:1]
    [key] = [k async for k in router._redis.scan_iter("md:bars:*")]
    assert 0 < await router._redis.ttl(key) <= 3600


async def _us_quote_priority(sm) -> None:
    async with sm() as s:
        s.add(ProviderPriority(asset_class=AssetClass.us_equity, capability=Capability.quote,
                               providers=["fake_a", "fake_b"]))
        await s.commit()


async def test_extended_quote_us_only_skips_providers_without_it_and_is_cached(
        env, monkeypatch):
    router, sm = env
    await _us_quote_priority(sm)
    ts = datetime(2026, 11, 17, 22, 30, tzinfo=UTC)
    calls: list = []

    async def get_extended(self, symbol, provider_symbol):
        calls.append((self.name, symbol, provider_symbol))
        return ExtendedQuote(symbol, "post", Decimal("255.4"), Decimal("257.46"), ts, self.name)

    monkeypatch.setattr(FakeB, "get_extended", get_extended, raising=False)
    e = await router.get_extended_quote("aapl")
    assert e == ExtendedQuote("AAPL", "post", Decimal("255.4"), Decimal("257.46"), ts, "fake_b")
    assert await router.get_extended_quote("AAPL") == e  # cached
    assert calls == [("fake_b", "AAPL", "AAPL")]  # fake_a has no extended hours: not called
    assert FakeA.calls == []
    assert await router.get_extended_quote("BTC-USD") is None  # not a US equity
    assert calls == [("fake_b", "AAPL", "AAPL")]


async def test_extended_quote_none_is_cached_and_no_provider_is_an_error(env, monkeypatch):
    router, sm = env
    with pytest.raises(SMTError):  # no US quote provider configured with extended hours
        await router.get_extended_quote("AAPL")
    await _us_quote_priority(sm)
    calls: list = []

    async def get_extended(self, symbol, provider_symbol):
        calls.append(symbol)

    monkeypatch.setattr(FakeB, "get_extended", get_extended, raising=False)
    assert await router.get_extended_quote("AAPL") is None
    assert await router.get_extended_quote("AAPL") is None
    assert calls == ["AAPL"]


async def test_poll_only_class_cached_quote_fresh_up_to_poll_interval(env):
    """eu_equity has no stream: a cached quote up to POLL_ONLY_FRESH_S old serves any caller
    (the engine's 5-s readers must not refetch from Yahoo every second); older, or an
    explicit refresh (max_age_s=0), goes to the providers."""
    from smtrading.marketdata import streaming
    from smtrading.marketdata.router import POLL_ONLY_FRESH_S

    assert POLL_ONLY_FRESH_S["eu_equity"] == 30 > streaming.OPEN_POLL_EVERY_S["eu_equity"]
    router, sm = env
    async with sm() as s:
        s.add(Instrument(symbol="EUNL.DE", name="iShares Core MSCI World",
                         asset_class=AssetClass.eu_equity, market="XETRA", currency="EUR"))
        await s.commit()
    now = datetime.now(UTC)
    q40 = Quote("EUNL.DE", None, None, Decimal(101), now - timedelta(seconds=40), "yahoo")
    await write_quote(router._redis, q40, fetched_at=q40.ts)
    with pytest.raises(SMTError):  # older than 30 s: a fetch (no eu_equity provider here)
        await router.get_quotes(["EUNL.DE"], max_age_s=5)
    q20 = Quote("EUNL.DE", None, None, Decimal(100), now - timedelta(seconds=20), "yahoo")
    await write_quote(router._redis, q20, fetched_at=q20.ts)
    assert (await router.get_quotes(["EUNL.DE"], max_age_s=5))["EUNL.DE"] == q20
    with pytest.raises(SMTError):  # an explicit refresh still goes to the providers
        await router.get_quotes(["EUNL.DE"], max_age_s=0)
