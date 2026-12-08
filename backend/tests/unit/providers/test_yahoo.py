import json
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

import smtrading.marketdata.providers  # noqa: F401
from smtrading.instruments.models import BASE_ASSET_CLASSES, AssetClass
from smtrading.marketdata.provider import ProviderUnsupported
from smtrading.marketdata.providers.yahoo import YahooProvider, screen_query
from smtrading.marketdata.registry import PROVIDERS
from smtrading.marketdata.types import Capability, ScreenFilter, Timeframe

FIX = Path(__file__).parents[2] / "fixtures" / "marketdata"


def fx(name: str):
    return json.loads((FIX / f"yahoo_{name}.json").read_text())


class FakeYF:
    """Replaces _YF: serves recorded fixtures and records the calls."""

    def __init__(self):
        self.calls: list[tuple] = []
        self.infos = {"AAPL": fx("info_AAPL"), "EURUSD=X": fx("info_EURUSD")}
        self.fasts = {
            "AAPL": fx("fast_info_AAPL"),
            "ENI.MI": fx("fast_info_ENIMI"),
            "EURUSD=X": fx("fast_info_EURUSD"),
            "SPY": fx("fast_info_AAPL"),
        }
        self.extended: dict[str, dict] = {}
        self.rows: dict[str, dict] = {}  # v7 quote rows by Yahoo symbol

    def batch_quote(self, syms, fields=None):
        self.calls.append(("batch_quote", tuple(syms)))
        return [self.rows[s] for s in syms if s in self.rows]

    def fast_info(self, sym):
        self.calls.append(("fast_info", sym))
        return self.fasts[sym]

    def info(self, sym):
        self.calls.append(("info", sym))
        return self.infos.get(sym, {})

    def extended_hours(self, sym):
        self.calls.append(("extended_hours", sym))
        return self.extended.get(sym, {})

    def history(self, sym, interval, start, end):
        self.calls.append(("history", sym, interval))
        return fx("history_60m" if interval == "60m" else "history_1d")

    def news(self, sym):
        return fx("news")

    def calendar(self, sym):
        return fx("calendar")

    def dividends(self, sym):
        return fx("dividends")

    def splits(self, sym):
        return fx("splits")

    def search(self, q):
        return fx("search")

    def screen(self, query):
        self.calls.append(("screen", query))
        return fx("screen")


@pytest.fixture
async def provider():
    async with httpx.AsyncClient() as http:
        p = YahooProvider({}, http)
        p._yf = FakeYF()
        yield p


def test_registered_and_capabilities():
    p = PROVIDERS["yahoo"]
    assert p is YahooProvider
    assert p.capabilities == {
        Capability.quote, Capability.bars, Capability.news, Capability.fundamentals,
        Capability.calendar, Capability.fx, Capability.search, Capability.screener,
    }  # fmt: skip
    assert p.asset_classes == frozenset(BASE_ASSET_CLASSES)  # never us_option (ruling, opzioni Task 4)
    assert p.requires_key is False and p.default_rate_limit_per_min == 60


def test_map_symbol(provider):
    m = provider.map_symbol
    assert m("AAPL", AssetClass.us_equity, None) == "AAPL"
    assert m("ENI.MI", AssetClass.eu_equity, None) == "ENI.MI"
    assert m("BTC-USD", AssetClass.crypto, None) == "BTC-USD"
    assert m("EURUSD", AssetClass.forex, None) == "EURUSD=X"
    assert m("EURUSD", AssetClass.forex, "EUR=X") == "EUR=X"
    with pytest.raises(ProviderUnsupported):
        m("EUR", AssetClass.forex, None)


def _row(sym, price, *, bid=None, ask=None, t=1794517201, qt="EQUITY"):
    return {"symbol": sym, "regularMarketPrice": price, "bid": bid, "ask": ask,
            "regularMarketTime": t, "quoteType": qt}


async def test_quotes_with_bid_ask(provider):
    provider._yf.rows["AAPL"] = _row("AAPL", 354.88, bid=355.09, ask=361.4)
    q = (await provider.get_quotes([("AAPL", "AAPL")]))["AAPL"]
    assert q.last == Decimal("354.88") and isinstance(q.last, Decimal)
    assert q.bid == Decimal("355.09") and q.ask == Decimal("361.4")
    assert q.ts == datetime.fromtimestamp(1794517201, UTC)
    assert q.provider == "yahoo"


async def test_quotes_are_one_v7_request_for_many_symbols(provider):
    """08/12/2026: two requests per symbol (fast_info + info) priced one token each drained
    Yahoo's 60 a minute with 59 EU symbols polled every 30 s. One v7 quote request serves
    up to QUOTE_BATCH symbols, price, book and time, and costs one token."""
    for s in ("SAN.MC", "BAS.DE", "NOKIA.HE"):
        provider._yf.rows[s] = _row(s, 10.5, bid=10.4, ask=10.6)
    items = [("SAN.MC", "SAN.MC"), ("BAS.DE", "BAS.DE"), ("NOKIA.HE", "NOKIA.HE")]
    got = await provider.get_quotes(items)
    assert set(got) == {"SAN.MC", "BAS.DE", "NOKIA.HE"}
    assert [c for c in provider._yf.calls if c[0] != "batch_quote"] == []
    assert provider._yf.calls == [("batch_quote", ("SAN.MC", "BAS.DE", "NOKIA.HE"))]
    assert provider.quote_cost(items) == 1
    assert YahooProvider.quote_batch_max == 50


async def test_quotes_chunked_by_fifty_and_priced_by_requests(provider):
    items = [(f"S{i}.DE", f"S{i}.DE") for i in range(120)]
    for _, ps in items:
        provider._yf.rows[ps] = _row(ps, 1.0)
    got = await provider.get_quotes(items)
    assert len(got) == 120
    sizes = [len(c[1]) for c in provider._yf.calls if c[0] == "batch_quote"]
    assert sizes == [50, 50, 20]
    assert provider.quote_cost(items) == 3
    assert provider.quote_cost(items[:50]) == 1 and provider.quote_cost(items[:51]) == 2
    # one provider symbol serving two canonical symbols is asked once
    provider._yf.calls.clear()
    got = await provider.get_quotes([("A", "S1.DE"), ("B", "S1.DE")])
    assert set(got) == {"A", "B"} and got["A"].symbol == "A" and got["B"].symbol == "B"
    assert provider._yf.calls == [("batch_quote", ("S1.DE",))]
    assert provider.quote_cost([("A", "S1.DE"), ("B", "S1.DE")]) == 1


async def test_quotes_missing_bid_ask_and_time(provider):
    provider._yf.rows["ENI.MI"] = _row("ENI.MI", 24.7, t=None)
    before = datetime.now(UTC)
    q = (await provider.get_quotes([("ENI.MI", "ENI.MI")]))["ENI.MI"]
    assert q.bid is None and q.ask is None and q.last == Decimal("24.7")
    assert before <= q.ts <= datetime.now(UTC)


async def test_quotes_zero_bid_ask_and_nan_price(provider):
    provider._yf.rows["AAPL"] = _row("AAPL", 354.88, bid=0, ask=0.0)
    q = (await provider.get_quotes([("AAPL", "AAPL")]))["AAPL"]
    assert q.bid is None and q.ask is None
    provider._yf.rows["AAPL"] = _row("AAPL", None)
    assert await provider.get_quotes([("AAPL", "AAPL")]) == {}


async def test_forex_and_crypto_quotes_have_no_book(provider):
    # Yahoo's forex book can be crossed and crypto has none: price and time only, as before
    provider._yf.rows["EURUSD=X"] = _row("EURUSD=X", 1.0869, bid=1.0829, ask=1.0823,
                                         qt="CURRENCY")
    provider._yf.rows["BTC-USD"] = _row("BTC-USD", 47680.6, bid=47000, ask=48000,
                                        qt="CRYPTOCURRENCY")
    got = await provider.get_quotes([("EURUSD", "EURUSD=X"), ("BTC-USD", "BTC-USD")])
    assert got["EURUSD"].last == Decimal("1.0869") and got["EURUSD"].bid is None
    assert got["EURUSD"].ask is None
    assert got["BTC-USD"].bid is None and got["BTC-USD"].ask is None


async def test_bars_interval_mapping_and_conversion(provider):
    start, end = datetime(2026, 11, 1, tzinfo=UTC), datetime(2026, 11, 12, tzinfo=UTC)
    bars = await provider.get_bars("AAPL", "AAPL", Timeframe.h1, start, end)
    assert ("history", "AAPL", "60m") in provider._yf.calls
    assert bars and bars == sorted(bars, key=lambda b: b.ts)
    assert bars[0].ts == datetime(2026, 11, 11, 14, 30, tzinfo=UTC)
    assert bars[0].close == Decimal("353.54") and bars[0].volume == Decimal("8019751.0")
    for tf, iv in [("1m", "1m"), ("5m", "5m"), ("15m", "15m"), ("1d", "1d"), ("1wk", "1wk")]:
        await provider.get_bars("AAPL", "AAPL", Timeframe(tf), start, end)
        assert ("history", "AAPL", iv) in provider._yf.calls


async def test_bars_skip_incomplete_rows(provider):
    rows = fx("history_1d")
    rows[0]["close"] = None
    provider._yf.history = lambda *a: rows
    bars = await provider.get_bars(
        "AAPL",
        "AAPL",
        Timeframe.d1,
        datetime(2026, 1, 1, tzinfo=UTC),
        datetime(2026, 12, 1, tzinfo=UTC),
    )
    assert len(bars) == len(rows) - 1


async def test_news(provider):
    news = await provider.get_news([("AAPL", "AAPL")], 3)
    assert len(news) == 3
    assert news == sorted(news, key=lambda n: n.ts, reverse=True)
    n = news[0]
    assert n.id and n.headline and n.ts.tzinfo is not None
    assert n.url.startswith("https://") and n.source and n.symbols == ("AAPL",)


async def test_news_merges_symbols_across_requests(provider):
    news = await provider.get_news([("AAPL", "AAPL"), ("MSFT", "MSFT")], 100)
    assert len(news) == len(fx("news"))  # same ids -> deduped
    assert all(n.symbols == ("AAPL", "MSFT") for n in news)


async def test_fundamentals(provider):
    f = await provider.get_fundamentals("AAPL", "AAPL")
    assert (
        f.name == "Apple Inc." and f.sector == "Technology" and f.industry == "Consumer Electronics"
    )
    assert f.market_cap == Decimal(5157180932096) and f.pe == Decimal("39.518932")
    assert f.eps == Decimal("8.98") and f.currency == "USD"
    assert f.high_52w == Decimal("359.3684") and f.low_52w is not None
    assert f.extra["beta"] == "1.089"
    empty = await provider.get_fundamentals("X", "X")
    assert empty.name is None and empty.pe is None and empty.market_cap is None


async def test_calendar_filters_by_range(provider):
    ev = await provider.get_calendar([("AAPL", "AAPL")], date(2026, 1, 1), date(2027, 3, 1))
    kinds = {(e.kind, e.date) for e in ev}
    assert ("earnings", date(2027, 1, 28)) in kinds
    assert ("dividend", date(2026, 2, 9)) in kinds and ("dividend", date(2026, 8, 10)) in kinds
    assert ("dividend", date(2025, 11, 10)) not in kinds
    assert not any(e.kind == "split" for e in ev)  # last split is 2020
    earn = next(e for e in ev if e.kind == "earnings")
    assert earn.data["eps_estimate"] == "2.91057"
    div = next(e for e in ev if e.date == date(2026, 2, 9))
    assert div.data == {"amount": "0.26", "currency": "USD"}
    # the currency lookup happens once per symbol, not once per dividend
    assert provider._yf.calls.count(("fast_info", "AAPL")) == 1
    assert [e.date for e in ev] == sorted(e.date for e in ev)


async def test_calendar_splits(provider):
    ev = await provider.get_calendar([("AAPL", "AAPL")], date(2020, 8, 1), date(2020, 9, 30))
    assert [(e.kind, e.data) for e in ev] == [("split", {"ratio": "4.0"})]


async def test_search(provider):
    hits = await provider.search("apple", 2)
    assert len(hits) == 2
    assert hits[0].symbol == "AAPL" and hits[0].name == "Apple Inc."
    assert hits[0].asset_class == AssetClass.us_equity and hits[0].exchange == "NASDAQ"
    assert hits[0].provider == "yahoo"
    assert hits[1].asset_class is None  # futures are not a tradable class here


def test_hit_class_eu_and_crypto():
    assert (
        YahooProvider._hit_class({"quoteType": "EQUITY", "exchange": "MIL"}) == AssetClass.eu_equity
    )
    assert YahooProvider._hit_class({"quoteType": "CRYPTOCURRENCY"}) == AssetClass.crypto
    assert YahooProvider._hit_class({"quoteType": "CURRENCY"}) == AssetClass.forex


async def test_screen_rows_are_decimal(provider):
    rows = await provider.screen(ScreenFilter(min_market_cap=Decimal(200000000000), limit=5))
    assert len(rows) == 5
    r = rows[0]
    assert set(r) == {
        "symbol",
        "name",
        "price",
        "change_pct",
        "market_cap",
        "volume",
        "pe",
        "sector",
    }
    assert r["symbol"] == "XOM" and r["name"] == "ExxonMobil Holdings Corporation"
    for k in ("price", "change_pct", "market_cap", "volume", "pe"):
        assert isinstance(r[k], Decimal)
    assert r["price"] == Decimal("169.78")
    assert provider._yf.calls[-1][1]["limit"] == 5


def test_screen_query_us_minimal():
    q = screen_query(ScreenFilter())
    assert q == {"query": {"operator": "EQ", "operands": ["region", "us"]}, "limit": 25}


def test_screen_query_full():
    f = ScreenFilter(
        asset_class=AssetClass.us_equity, sector="Technology",
        min_market_cap=Decimal(1000000000), max_market_cap=Decimal(5000000000),
        min_change_pct=Decimal(2), max_change_pct=Decimal("9.5"),
        min_volume=Decimal(100000), max_pe=Decimal(25), limit=10,
    )  # fmt: skip
    q = screen_query(f)
    assert q["limit"] == 10 and q["query"]["operator"] == "AND"
    assert q["query"]["operands"] == [
        {"operator": "EQ", "operands": ["region", "us"]},
        {"operator": "EQ", "operands": ["sector", "Technology"]},
        {"operator": "GT", "operands": ["intradaymarketcap", "1000000000"]},
        {"operator": "LT", "operands": ["intradaymarketcap", "5000000000"]},
        {"operator": "GT", "operands": ["percentchange", "2"]},
        {"operator": "LT", "operands": ["percentchange", "9.5"]},
        {"operator": "GT", "operands": ["dayvolume", "100000"]},
        {"operator": "LT", "operands": ["peratio.lasttwelvemonths", "25"]},
    ]


def test_screen_query_eu_regions():
    q = screen_query(ScreenFilter(asset_class=AssetClass.eu_equity))["query"]
    assert q["operator"] == "OR"
    regions = [o["operands"][1] for o in q["operands"]]
    assert "it" in regions and "de" in regions and "us" not in regions


async def test_health_check(provider):
    await provider.health_check()
    assert ("fast_info", "SPY") in provider._yf.calls
    provider._yf.fasts["SPY"] = {"lastPrice": None}
    with pytest.raises(RuntimeError):
        await provider.health_check()


async def test_a_failing_chunk_drops_its_symbols_only(provider):
    items = [(f"S{i}.DE", f"S{i}.DE") for i in range(60)]
    for _, ps in items:
        provider._yf.rows[ps] = _row(ps, 1.0)
    orig = provider._yf.batch_quote

    def flaky(syms, fields):
        if "S55.DE" in syms:
            raise RuntimeError("boom")
        return orig(syms, fields)

    provider._yf.batch_quote = flaky
    got = await provider.get_quotes(items)
    assert set(got) == {f"S{i}.DE" for i in range(50)}


async def test_calendar_dividend_currency_falls_back_to_none(provider):
    def boom(sym):
        raise RuntimeError("429")

    provider._yf.fast_info = boom
    ev = await provider.get_calendar([("AAPL", "AAPL")], date(2026, 1, 1), date(2026, 12, 31))
    divs = [e for e in ev if e.kind == "dividend"]
    assert divs and all(e.data["currency"] is None for e in divs)


def _slow_calendar_yf(provider, delay=0.05):
    """Every calendar call sleeps and counts how many run at once; the fixtures are tagged
    per symbol so the merged output can be checked."""
    import threading
    import time

    lock = threading.Lock()
    state = {"now": 0, "max": 0}
    yf = provider._yf

    def slow(fn):
        def wrapped(sym):
            with lock:
                state["now"] += 1
                state["max"] = max(state["max"], state["now"])
            time.sleep(delay)
            with lock:
                state["now"] -= 1
            return fn(sym)
        return wrapped

    yf.calendar = slow(yf.calendar)
    yf.dividends = slow(yf.dividends)
    yf.splits = slow(yf.splits)
    yf.fast_info = slow(lambda sym: fx("fast_info_AAPL"))
    return state


async def test_calendar_symbols_fetched_concurrently_and_bounded(provider):
    from smtrading.marketdata.providers.yahoo import MAX_CONCURRENT_CALLS

    symbols = [(f"S{i}", f"S{i}.MI") for i in range(12)]
    start, end = date(2020, 1, 1), date(2027, 12, 31)
    state = _slow_calendar_yf(provider)
    ev = await provider.get_calendar(symbols, start, end)
    assert 1 < state["max"] <= MAX_CONCURRENT_CALLS
    # identical to asking one symbol at a time and merging (same events, same sort)
    expected = []
    for item in symbols:
        expected.extend(await provider.get_calendar([item], start, end))
    expected.sort(key=lambda e: (e.date, e.symbol, e.kind))
    assert ev == expected
    assert {e.symbol for e in ev} == {c for c, _ in symbols}


async def test_calendar_one_symbol_failing_fails_the_call(provider):
    """As before the concurrency: a symbol whose call raises fails the whole call (the router
    then tries the next provider)."""
    orig = provider._yf.dividends

    def flaky(sym):
        if sym == "BAD.MI":
            raise RuntimeError("boom")
        return orig(sym)

    provider._yf.dividends = flaky
    with pytest.raises(RuntimeError, match="boom"):
        await provider.get_calendar(
            [("AAPL", "AAPL"), ("BAD", "BAD.MI"), ("ENI", "ENI.MI")],
            date(2026, 1, 1), date(2026, 12, 31),
        )


async def test_all_quotes_failing_raises(provider):
    def boom(syms, fields):
        raise RuntimeError("yahoo down")

    provider._yf.batch_quote = boom
    with pytest.raises(RuntimeError, match="yahoo down"):
        await provider.get_quotes([("AAPL", "AAPL"), ("ENI.MI", "ENI.MI")])


async def test_no_price_without_errors_returns_empty(provider):
    # no exception raised: an empty answer means "no data", not an outage
    provider._yf.rows["AAPL"] = _row("AAPL", None)
    assert await provider.get_quotes([("AAPL", "AAPL")]) == {}
    assert await provider.get_quotes([("ENI.MI", "ENI.MI")]) == {}  # absent from the answer


async def test_fx_rate_from_fast_info(provider):
    rate = await provider.get_fx_rate("EUR", "USD")
    assert rate == Decimal("1.1057055") and isinstance(rate, Decimal)
    assert ("fast_info", "EURUSD=X") in provider._yf.calls


async def test_fx_rate_without_price_raises(provider):
    provider._yf.fasts["EURUSD=X"] = {"lastPrice": None}
    with pytest.raises(RuntimeError):
        await provider.get_fx_rate("EUR", "USD")


def test_float32_noise_is_normalised():
    from smtrading.marketdata.providers.yahoo import _dec

    assert _dec(358.5299987792969) == Decimal("358.53")
    assert _dec(354.8800048828125) == Decimal("354.88")
    assert _dec(104523.45) == Decimal("104523.45")  # a real double is kept as is
    assert _dec(0.1) == Decimal("0.1")


FRI_CLOSE = 1794517201  # regularMarketTime of the AAPL fixture
EXT = {"regular_price": 354.88, "regular_time": FRI_CLOSE}


async def test_extended_post_market(provider):
    provider._yf.extended["AAPL"] = {
        **EXT, "post_price": 354.6, "post_time": FRI_CLOSE + 5000,
        "pre_price": 356.0, "pre_time": FRI_CLOSE - 30000,  # this morning: before the close
    }
    e = await provider.get_extended("AAPL", "AAPL")
    assert e is not None and e.session == "post" and e.symbol == "AAPL"
    assert e.price == Decimal("354.6") and e.regular_close == Decimal("354.88")
    assert e.ts == datetime.fromtimestamp(FRI_CLOSE + 5000, UTC) and e.provider == "yahoo"


async def test_extended_pre_market_is_newer_than_last_post(provider):
    provider._yf.extended["AAPL"] = {
        **EXT, "post_price": 354.6, "post_time": FRI_CLOSE + 5000,
        "pre_price": 350.1, "pre_time": FRI_CLOSE + 250000,
    }
    e = await provider.get_extended("AAPL", "AAPL")
    assert e is not None and e.session == "pre" and e.price == Decimal("350.1")


async def test_extended_none_without_data_or_only_before_the_close(provider):
    assert await provider.get_extended("AAPL", "AAPL") is None
    provider._yf.extended["AAPL"] = {**EXT, "pre_price": 356.0, "pre_time": FRI_CLOSE - 1}
    assert await provider.get_extended("AAPL", "AAPL") is None
    provider._yf.extended["AAPL"] = {"post_price": 354.6, "post_time": FRI_CLOSE + 5}
    assert await provider.get_extended("AAPL", "AAPL") is None  # no regular close to compare


async def test_day_changes_one_batch_call(provider):
    rows = [
        {"symbol": "ENI.MI", "regularMarketPrice": 24.7, "regularMarketPreviousClose": 24.955,
         "regularMarketTime": 1795106375},
        {"symbol": "EURUSD=X", "regularMarketPrice": 1.1, "regularMarketPreviousClose": None,
         "regularMarketTime": 1795106375},  # no previous close: left out
        {"symbol": "SAP.DE", "regularMarketPrice": 187.02,
         "regularMarketPreviousClose": 193.92, "regularMarketTime": True},  # bad time
    ]
    seen = []

    def batch_quote(syms):
        seen.append(syms)
        return rows

    provider._yf.batch_quote = batch_quote
    got = await provider.get_day_changes(
        [("ENI.MI", "ENI.MI"), ("EURUSD", "EURUSD=X"), ("SAP.DE", "SAP.DE"), ("X.MI", "X.MI")])
    assert seen == [["ENI.MI", "EURUSD=X", "SAP.DE", "X.MI"]]
    assert list(got) == ["ENI.MI"]
    dc = got["ENI.MI"]
    assert (dc.last, dc.prev_close, dc.provider) == (Decimal("24.7"), Decimal("24.955"), "yahoo")
    assert round(dc.change_pct, 2) == Decimal("-1.02")
    assert dc.ts == datetime.fromtimestamp(1795106375, UTC)
    assert YahooProvider.day_change_chunk == 50 and YahooProvider.day_change_cost == 1


async def test_crypto_yahoo_does_not_have_is_skipped_for_a_while(provider, monkeypatch):
    """A coin Yahoo does not list (empty daily history / no price) is not asked again for
    MISS_TTL_S: the router moves on (unsupported, no error) instead of a Yahoo call per run.
    Equities are never remembered (a Yahoo glitch on SPY must not hide it)."""
    from smtrading.marketdata.providers import yahoo

    t = {"now": 1000.0}
    monkeypatch.setattr(yahoo, "_clock", lambda: t["now"])
    yahoo._missing.clear()
    calls = provider._yf.calls
    provider._yf.history = lambda sym, interval, start, end: calls.append(("history", sym)) or []
    start, end = datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 6, 1, tzinfo=UTC)

    # a short daily range can be empty for a listed coin (today's bar not out yet)
    assert await provider.get_bars("NEW-USD", "NEW-USD", Timeframe.d1, end, end) == []
    assert not yahoo._known_missing("NEW-USD")
    calls.remove(("history", "NEW-USD"))
    assert await provider.get_bars("NEW-USD", "NEW-USD", Timeframe.d1, start, end) == []
    with pytest.raises(ProviderUnsupported):
        await provider.get_bars("NEW-USD", "NEW-USD", Timeframe.d1, start, end)
    with pytest.raises(ProviderUnsupported):
        await provider.get_quotes([("NEW-USD", "NEW-USD")])
    assert [c for c in calls if "NEW-USD" in c[1]] == [("history", "NEW-USD")]

    assert await provider.get_quotes([("GONE", "GONE")]) == {}
    assert await provider.get_quotes([("GONE", "GONE")]) == {}
    assert calls.count(("batch_quote", ("GONE",))) == 2  # equities: never remembered

    # a coin absent from the v7 answer is remembered too
    assert await provider.get_quotes([("OLD-USD", "OLD-USD")]) == {}
    with pytest.raises(ProviderUnsupported):
        await provider.get_quotes([("OLD-USD", "OLD-USD")])

    t["now"] += yahoo.MISS_TTL_S + 1
    assert await provider.get_bars("NEW-USD", "NEW-USD", Timeframe.d1, start, end) == []
    assert calls.count(("history", "NEW-USD")) == 2
    yahoo._missing.clear()
