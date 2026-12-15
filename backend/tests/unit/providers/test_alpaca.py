"""Fixture provenance (no API keys available, so no recorded responses): examples from the official
Alpaca Market Data docs, checked 2026-11-13.
- alpaca_stock_quotes_latest / alpaca_stock_trades_latest:
  https://docs.alpaca.markets/reference/stocklatestquotes-1 , .../stocklatesttrades-1
- alpaca_stock_bars(+_page2): https://docs.alpaca.markets/reference/stockbars (page2 hand-made, same shape)
- alpaca_crypto_quotes_latest / alpaca_crypto_trades_latest:
  https://docs.alpaca.markets/reference/cryptolatestquotes-1 , .../cryptolatesttrades-1
- alpaca_crypto_bars: https://docs.alpaca.markets/reference/cryptobars-1
- alpaca_news: https://docs.alpaca.markets/reference/news-3
- alpaca_ws_stock_quote: https://docs.alpaca.markets/docs/real-time-stock-pricing-data
- alpaca_ws_crypto_quote: https://docs.alpaca.markets/docs/real-time-crypto-pricing-data
"""

import asyncio
import contextlib
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
import respx
import websockets

import smtrading.marketdata.providers  # noqa: F401
from smtrading.instruments.models import AssetClass
from smtrading.marketdata.provider import ProviderUnsupported
from smtrading.marketdata.providers.alpaca import AlpacaProvider, parse_alpaca_ws
from smtrading.marketdata.registry import PROVIDERS
from smtrading.marketdata.types import Capability, Timeframe

FIX = Path(__file__).parents[2] / "fixtures" / "marketdata"
API = "https://data.alpaca.markets"
CONFIG = {"key_id": "KID", "secret_key": "SEC"}


def fixture(name: str) -> str:
    return (FIX / name).read_text()


@pytest.fixture
async def provider():
    async with httpx.AsyncClient() as http:
        yield AlpacaProvider(dict(CONFIG), http)


def test_registered_and_metadata():
    assert PROVIDERS["alpaca"] is AlpacaProvider
    assert AlpacaProvider.capabilities == {
        Capability.quote, Capability.bars, Capability.stream, Capability.news}
    assert AlpacaProvider.asset_classes == {AssetClass.us_equity, AssetClass.crypto}
    assert AlpacaProvider.requires_key is True
    assert AlpacaProvider.config_fields == ("key_id", "secret_key")  # read by _credentials
    assert AlpacaProvider.default_rate_limit_per_min == 200


def test_map_symbol(provider):
    assert provider.map_symbol("AAPL", AssetClass.us_equity, None) == "AAPL"
    # share classes (05/12): Alpaca refuses BF-B with a 400 for the whole request
    assert provider.map_symbol("BF-B", AssetClass.us_equity, None) == "BF.B"
    assert provider.map_symbol("BRK-B", AssetClass.us_equity, None) == "BRK.B"
    assert provider.map_symbol("BTC-USD", AssetClass.crypto, None) == "BTC/USD"
    assert provider.map_symbol("AAPL", AssetClass.us_equity, "XYZ") == "XYZ"
    for symbol, ac in (("ENI.MI", AssetClass.eu_equity), ("EURUSD=X", AssetClass.forex),
                       ("BTC", AssetClass.crypto)):
        with pytest.raises(ProviderUnsupported):
            provider.map_symbol(symbol, ac, None)


async def test_empty_config_is_safe_and_unsupported():
    async with httpx.AsyncClient() as http:
        p = AlpacaProvider({}, http)
        with pytest.raises(ProviderUnsupported):
            await p.get_quotes([("AAPL", "AAPL")])
        with pytest.raises(ProviderUnsupported):
            await p.health_check()
        with pytest.raises(ProviderUnsupported):
            async for _ in p.stream([("AAPL", "AAPL")]):
                pass


@respx.mock
async def test_stock_quotes(provider):
    q = respx.get(f"{API}/v2/stocks/quotes/latest").respond(200, text=fixture("alpaca_stock_quotes_latest.json"))
    t = respx.get(f"{API}/v2/stocks/trades/latest").respond(200, text=fixture("alpaca_stock_trades_latest.json"))
    quotes = await provider.get_quotes([("AAPL", "AAPL"), ("TSLA", "TSLA")])
    req = q.calls.last.request
    assert req.headers["APCA-API-KEY-ID"] == "KID" and req.headers["APCA-API-SECRET-KEY"] == "SEC"
    assert req.url.params["symbols"] == "AAPL,TSLA" and req.url.params["feed"] == "iex"
    assert t.called
    aapl = quotes["AAPL"]
    assert (aapl.bid, aapl.ask, aapl.last) == (Decimal("172.62"), Decimal("172.7"), Decimal("172.78"))
    assert isinstance(aapl.bid, Decimal) and aapl.provider == "alpaca"
    assert aapl.ts == datetime(2022, 8, 17, 10, 7, 40, 286587, tzinfo=UTC)
    assert quotes["TSLA"].last is None and quotes["TSLA"].bid == Decimal("911.3")
    # the last trade keeps its own time (15/12: a trade of yesterday is no price today)
    assert aapl.last_ts == datetime(2022, 8, 17, 9, 50, 43, 361102, tzinfo=UTC)
    assert quotes["TSLA"].last_ts is None


@respx.mock
async def test_feed_from_config():
    respx.get(f"{API}/v2/stocks/quotes/latest").respond(200, json={"quotes": {}})
    trades = respx.get(f"{API}/v2/stocks/trades/latest").respond(200, json={"trades": {}})
    async with httpx.AsyncClient() as http:
        p = AlpacaProvider({**CONFIG, "feed": "sip"}, http)
        assert await p.get_quotes([("AAPL", "AAPL")]) == {}
    assert trades.calls.last.request.url.params["feed"] == "sip"


@respx.mock
async def test_crypto_quotes(provider):
    respx.get(f"{API}/v1beta3/crypto/us/latest/quotes").respond(200, text=fixture("alpaca_crypto_quotes_latest.json"))
    respx.get(f"{API}/v1beta3/crypto/us/latest/trades").respond(200, text=fixture("alpaca_crypto_trades_latest.json"))
    quotes = await provider.get_quotes([("BTC-USD", "BTC/USD")])
    btc = quotes["BTC-USD"]
    assert (btc.bid, btc.ask, btc.last) == (Decimal(29058), Decimal(29059), Decimal(29791))
    assert set(quotes) == {"BTC-USD"}


@respx.mock
async def test_stock_bars_paginated(provider):
    route = respx.get(f"{API}/v2/stocks/bars").mock(side_effect=[
        httpx.Response(200, text=fixture("alpaca_stock_bars.json")),
        httpx.Response(200, text=fixture("alpaca_stock_bars_page2.json")),
    ])
    start = datetime(2022, 1, 3, 9, 0, tzinfo=UTC)
    bars = await provider.get_bars("AAPL", "AAPL", Timeframe.m1, start, datetime(2022, 1, 3, 10, tzinfo=UTC))
    p0, p1 = (c.request.url.params for c in route.calls)
    assert p0["timeframe"] == "1Min" and p0["symbols"] == "AAPL" and p0["feed"] == "iex"
    assert p0["start"] == "2022-01-03T09:00:00Z" and p0["end"] == "2022-01-03T10:00:00Z"
    assert "page_token" not in p0 and p1["page_token"].startswith("QUFQ")
    assert [b.close for b in bars] == [Decimal("178.21"), Decimal("178.3"), Decimal("178.5")]
    assert bars[0].volume == Decimal(1118) and bars[0].ts == start


@respx.mock
async def test_historical_feed_only_for_old_bars():
    route = respx.get(f"{API}/v2/stocks/bars").respond(200, json={"bars": {}})
    async with httpx.AsyncClient() as http:
        p = AlpacaProvider({**CONFIG, "historical_feed": "sip"}, http)
        await p.get_bars("AAPL", "AAPL", Timeframe.m1, datetime(2022, 1, 3, 9, tzinfo=UTC), datetime(2022, 1, 3, 10, tzinfo=UTC))
        assert route.calls.last.request.url.params["feed"] == "sip"
        now = datetime.now(UTC)
        await p.get_bars("AAPL", "AAPL", Timeframe.m1, now - timedelta(hours=1), now)  # the last 15 minutes: the live feed
        assert route.calls.last.request.url.params["feed"] == "iex"


@respx.mock
async def test_a_mistyped_historical_feed_is_ignored():
    route = respx.get(f"{API}/v2/stocks/bars").respond(200, json={"bars": {}})
    async with httpx.AsyncClient() as http:
        for value, feed in (("sipp", "iex"), ("", "iex"), (" SIP ", "sip")):
            p = AlpacaProvider({**CONFIG, "historical_feed": value}, http)
            await p.get_bars("AAPL", "AAPL", Timeframe.m1, datetime(2022, 1, 3, 9, tzinfo=UTC), datetime(2022, 1, 3, 10, tzinfo=UTC))
            assert route.calls.last.request.url.params["feed"] == feed


@respx.mock
async def test_crypto_bars_and_timeframes(provider):
    route = respx.get(f"{API}/v1beta3/crypto/us/bars").respond(200, text=fixture("alpaca_crypto_bars.json"))
    now = datetime.now(UTC)
    bars = await provider.get_bars("BTC-USD", "BTC/USD", Timeframe.h1, now, now)
    assert bars[0].volume == Decimal("0.01") and bars[0].high == Decimal(29003)
    assert "feed" not in route.calls.last.request.url.params
    for tf, expected in (("5m", "5Min"), ("15m", "15Min"), ("1h", "1Hour"), ("1d", "1Day"), ("1wk", "1Week")):
        await provider.get_bars("BTC-USD", "BTC/USD", Timeframe(tf), now, now)
        assert route.calls.last.request.url.params["timeframe"] == expected


@respx.mock
async def test_news(provider):
    route = respx.get(f"{API}/v1beta1/news").respond(200, text=fixture("alpaca_news.json"))
    [n] = await provider.get_news([("TSLA", "TSLA"), ("BTC-USD", "BTC/USD")], 5)
    params = route.calls.last.request.url.params
    assert params["symbols"] == "TSLA,BTCUSD" and params["limit"] == "5"
    assert n.id == "62429279" and n.source == "benzinga" and n.symbols == ("TSLA",)
    assert n.ts == datetime(2026, 10, 18, 12, 51, 2, tzinfo=UTC)


@respx.mock
async def test_health_check_ok_and_invalid_key(provider):
    route = respx.get(f"{API}/v2/stocks/quotes/latest").respond(200, json={"quotes": {}})
    await provider.health_check()
    assert route.calls.last.request.url.params["symbols"] == "SPY"
    for status in (401, 403):
        route.respond(status, json={"message": "forbidden."})
        with pytest.raises(RuntimeError, match="chiave non valida"):
            await provider.health_check()


@respx.mock
async def test_server_error_propagates(provider):
    respx.get(f"{API}/v2/stocks/quotes/latest").respond(503)
    with pytest.raises(httpx.HTTPStatusError):
        await provider.get_quotes([("AAPL", "AAPL")])


@respx.mock
async def test_router_falls_back_after_401(fresh_db, redis_url, monkeypatch):
    """Review Focus 3: a rejected key makes the router serve the quote from the next provider."""
    import redis.asyncio as aioredis
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from smtrading.common.db import make_engine
    from smtrading.connectors.models import Connector, ProviderPriority
    from smtrading.instruments.models import Instrument
    from smtrading.marketdata.provider import DataProvider
    from smtrading.marketdata.router import MarketDataRouter
    from smtrading.marketdata.types import Quote

    class Second(DataProvider):
        name = "fake_second"
        capabilities = frozenset({Capability.quote})
        asset_classes = frozenset({AssetClass.us_equity})

        def _default_symbol(self, symbol, asset_class):
            return symbol

        async def get_quotes(self, items):
            return {s: Quote(s, Decimal(1), Decimal(2), Decimal("1.5"), datetime.now(UTC), self.name)
                    for s, _ in items}

    monkeypatch.setenv("SMT_DATABASE_URL", fresh_db)
    monkeypatch.setenv("SMT_REDIS_URL", redis_url)
    monkeypatch.setenv("SMT_MASTER_KEY", "test-master-key")
    monkeypatch.setenv("SMT_ADMIN_EMAIL", "admin@example.com")
    monkeypatch.setenv("SMT_ADMIN_PASSWORD", "test-password")
    monkeypatch.setitem(PROVIDERS, "fake_second", Second)
    engine = make_engine(fresh_db)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    async with sm() as s:
        s.add_all([
            Connector(name="alpaca", enabled=True),
            Connector(name="fake_second", enabled=True),
            ProviderPriority(asset_class=AssetClass.us_equity, capability=Capability.quote,
                             providers=["alpaca", "fake_second"]),
            Instrument(symbol="AAPL", name="Apple", asset_class=AssetClass.us_equity,
                       market="us", currency="USD"),
        ])
        await s.commit()
    redis = aioredis.from_url(redis_url, decode_responses=True)
    await redis.flushdb()
    respx.route(host="data.alpaca.markets").respond(401, json={"message": "unauthorized."})
    respx.route(host__regex=".*").pass_through()
    try:
        async with httpx.AsyncClient() as http:
            router = MarketDataRouter(sm, redis, http)
            quotes = await router.get_quotes(["AAPL"])
    finally:
        await redis.aclose()
        await engine.dispose()
    assert quotes["AAPL"].provider == "fake_second"


def test_parse_alpaca_ws_stock_and_crypto():
    [q] = parse_alpaca_ws(json.loads(fixture("alpaca_ws_stock_quote.json"), parse_float=Decimal))
    assert q.symbol == "AMD" and (q.bid, q.ask) == (Decimal("91.95"), Decimal("91.98"))
    assert isinstance(q.bid, Decimal) and q.provider == "alpaca" and q.last is None
    assert q.ts == datetime(2023, 4, 6, 11, 54, 21, 670905, tzinfo=UTC)
    [c] = parse_alpaca_ws(json.loads(fixture("alpaca_ws_crypto_quote.json"), parse_float=Decimal))
    assert c.symbol == "BAT-USD" and c.ask == Decimal("0.3581")
    [m] = parse_alpaca_ws(json.loads(fixture("alpaca_ws_crypto_quote.json")), {"BAT/USD": "BAT-USD"})
    assert m.symbol == "BAT-USD"


def test_parse_alpaca_ws_keeps_the_time_of_the_last_trade():
    """A quote message carries the last trade forward with that trade's own time: the quote
    looks fresh, the trade may be of yesterday (15/12, review area 6 point 11)."""
    rev = {"MCK": "MCK"}
    state: dict = {}
    [t] = parse_alpaca_ws([{"T": "t", "S": "MCK", "p": 1054.465, "t": "2026-12-14T21:00:00Z"}],
                          rev, state)
    assert t.last_ts == datetime(2026, 12, 14, 21, 0, tzinfo=UTC)
    [q] = parse_alpaca_ws([{"T": "q", "S": "MCK", "bp": 1000.35, "t": "2026-12-15T14:30:00Z"}],
                          rev, state)
    assert q.ts == datetime(2026, 12, 15, 14, 30, tzinfo=UTC)
    assert q.last == Decimal("1054.465") and q.last_ts == datetime(2026, 12, 14, 21, 0, tzinfo=UTC)
    [n] = parse_alpaca_ws([{"T": "q", "S": "MCK", "bp": 1, "ap": 2, "t": "2026-12-15T14:30:01Z"}],
                          rev, {})
    assert n.last is None and n.last_ts is None


def test_parse_alpaca_ws_ignores_noise():
    rev = {"AMD": "AMD"}
    msgs = [
        {"T": "success", "msg": "connected"},
        {"T": "subscription", "quotes": ["AMD"]},
        {"T": "t", "S": "AMD", "p": 1},
        {"T": "q", "S": "NVDA", "bp": 1, "ap": 2},
        {"T": "q", "bp": 1},
        "junk",
    ]
    assert parse_alpaca_ws(msgs, rev) == []
    [q] = parse_alpaca_ws([{"T": "q", "S": "AMD", "bp": 0, "ap": 2, "t": "2023-04-06T11:54:21Z"}], rev)
    assert q.bid is None and q.ask == Decimal(2)


async def test_stream_auth_subscribe_two_quotes():
    received: list[dict] = []

    async def handler(ws):
        await ws.send('[{"T":"success","msg":"connected"}]')
        received.append(json.loads(await ws.recv()))
        await ws.send('[{"T":"success","msg":"authenticated"}]')
        received.append(json.loads(await ws.recv()))
        await ws.send('[{"T":"subscription","quotes":["AAPL","TSLA"]}]')
        await ws.send('[{"T":"q","S":"AAPL","bp":172.6,"ap":172.7,"t":"2026-11-13T10:00:00Z"},'
                      '{"T":"q","S":"TSLA","bp":911.3,"ap":911.6,"t":"2026-11-13T10:00:01Z"}]')

    async with websockets.serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        async with httpx.AsyncClient() as http:
            p = AlpacaProvider({**CONFIG, "ws_url": f"ws://127.0.0.1:{port}"}, http)
            quotes = []
            with pytest.raises(ConnectionError):
                async for q in p.stream([("AAPL", "AAPL"), ("TSLA", "TSLA")]):
                    quotes.append(q)
    assert received == [
        {"action": "auth", "key": "KID", "secret": "SEC"},
        {"action": "subscribe", "quotes": ["AAPL", "TSLA"], "trades": ["AAPL", "TSLA"]},
    ]
    assert [q.symbol for q in quotes] == ["AAPL", "TSLA"] and quotes[1].ask == Decimal("911.6")


async def test_stream_crypto_maps_symbols_back():
    async def handler(ws):
        await ws.send('[{"T":"success","msg":"connected"}]')
        await ws.recv()
        await ws.send('[{"T":"success","msg":"authenticated"}]')
        sub = json.loads(await ws.recv())
        assert sub["quotes"] == ["BTC/USD"] and sub["trades"] == ["BTC/USD"]
        await ws.send(fixture("alpaca_ws_crypto_quote.json"))  # BAT/USD: not subscribed, dropped
        await ws.send('[{"T":"q","S":"BTC/USD","bp":1,"ap":2,"t":"2026-11-13T10:00:00Z"}]')

    async with websockets.serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        async with httpx.AsyncClient() as http:
            p = AlpacaProvider({**CONFIG, "ws_url": f"ws://127.0.0.1:{port}"}, http)
            quotes = []
            with pytest.raises(ConnectionError):
                async for q in p.stream([("BTC-USD", "BTC/USD")]):
                    quotes.append(q)
    assert [q.symbol for q in quotes] == ["BTC-USD"]


async def test_stream_auth_error_is_connection_error():
    async def handler(ws):
        await ws.send('[{"T":"success","msg":"connected"}]')
        await ws.recv()
        await ws.send('[{"T":"error","code":402,"msg":"auth failed"}]')

    async with websockets.serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        async with httpx.AsyncClient() as http:
            p = AlpacaProvider({**CONFIG, "ws_url": f"ws://127.0.0.1:{port}"}, http)
            with pytest.raises(ConnectionError, match="auth failed"):
                async for _ in p.stream([("AAPL", "AAPL")]):
                    pass


async def test_stream_connection_limit_is_refused_with_a_long_wait():
    """Alpaca's free data allows one socket per key: 406 «connection limit exceeded» (live
    21/11 08:51 UTC, after a drop without close frame) is StreamRefused, with a wait long
    enough for Alpaca to drop the other session, instead of a 1-2-4 s reconnect loop."""
    from smtrading.marketdata.provider import StreamRefused
    from smtrading.marketdata.providers.alpaca import CONNECTION_LIMIT_RETRY_S

    async def handler(ws):
        await ws.send('[{"T":"success","msg":"connected"}]')
        await ws.recv()
        await ws.send('[{"T":"error","code":406,"msg":"connection limit exceeded"}]')

    async with websockets.serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        async with httpx.AsyncClient() as http:
            p = AlpacaProvider({**CONFIG, "ws_url": f"ws://127.0.0.1:{port}"}, http)
            with pytest.raises(StreamRefused, match="connection limit") as e:
                async for _ in p.stream([("AAPL", "AAPL")]):
                    pass
    assert isinstance(e.value, ConnectionError)
    assert e.value.retry_after_s == CONNECTION_LIMIT_RETRY_S >= 120


async def test_stream_handshake_failure_is_connection_error():
    async with httpx.AsyncClient() as http:
        p = AlpacaProvider({**CONFIG, "ws_url": "ws://127.0.0.1:1"}, http)
        with pytest.raises(ConnectionError):
            async for _ in p.stream([("AAPL", "AAPL")]):
                pass


def test_parse_alpaca_ws_merges_trades_and_quotes_per_symbol():
    rev = {"SPY": "SPY", "QQQ": "QQQ"}
    state: dict = {}
    # a trade before any quote: last only
    [a] = parse_alpaca_ws([{"T": "t", "S": "SPY", "i": 1, "x": "V", "p": 741.05, "s": 100,
                            "t": "2026-11-16T15:00:00.1Z", "c": ["@"], "z": "B"}], rev, state)
    assert (a.bid, a.ask, a.last) == (None, None, Decimal("741.05"))
    assert a.ts == datetime(2026, 11, 16, 15, 0, 0, 100000, tzinfo=UTC)
    # a quote keeps the last known trade price
    [b] = parse_alpaca_ws([{"T": "q", "S": "SPY", "bx": "V", "bp": 741.0, "bs": 2, "ax": "V",
                            "ap": 741.1, "as": 3, "t": "2026-11-16T15:00:01Z", "c": ["R"], "z": "B"}],
                          rev, state)
    assert (b.bid, b.ask, b.last) == (Decimal("741.0"), Decimal("741.1"), Decimal("741.05"))
    assert b.ts == datetime(2026, 11, 16, 15, 0, 1, tzinfo=UTC)
    # a trade keeps the last known bid/ask; symbols do not mix
    [c, d] = parse_alpaca_ws([{"T": "t", "S": "SPY", "p": 741.2, "t": "2026-11-16T15:00:02Z"},
                              {"T": "q", "S": "QQQ", "bp": 610, "ap": 611, "t": "2026-11-16T15:00:02Z"}],
                             rev, state)
    assert (c.symbol, c.bid, c.ask, c.last) == ("SPY", Decimal("741.0"), Decimal("741.1"), Decimal("741.2"))
    assert c.ts == datetime(2026, 11, 16, 15, 0, 2, tzinfo=UTC)
    assert (d.symbol, d.last) == ("QQQ", None)
    # a late (older) message never moves the time backwards
    [e] = parse_alpaca_ws([{"T": "q", "S": "SPY", "bp": 740.9, "ap": 741.3, "t": "2026-11-16T14:59:59Z"}],
                          rev, state)
    assert (e.bid, e.last, e.ts) == (Decimal("740.9"), Decimal("741.2"), datetime(2026, 11, 16, 15, 0, 2, tzinfo=UTC))
    # a trade without a valid price or time is dropped
    assert parse_alpaca_ws([{"T": "t", "S": "SPY", "p": 0, "t": "2026-11-16T15:00:03Z"},
                            {"T": "t", "S": "SPY", "p": 742}], rev, state) == []


async def test_stream_trades_fill_last_keeping_bid_ask():
    async def handler(ws):
        await ws.send('[{"T":"success","msg":"connected"}]')
        await ws.recv()
        await ws.send('[{"T":"success","msg":"authenticated"}]')
        await ws.recv()
        await ws.send('[{"T":"subscription","trades":["SPY"],"quotes":["SPY"]}]')
        await ws.send('[{"T":"q","S":"SPY","bp":741.0,"ap":741.1,"t":"2026-11-16T15:00:00Z"}]')
        await ws.send('[{"T":"t","S":"SPY","i":52983525029461,"x":"V","p":741.05,"s":10,'
                      '"t":"2026-11-16T15:00:01Z","c":["@","I"],"z":"B"}]')

    async with websockets.serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        async with httpx.AsyncClient() as http:
            p = AlpacaProvider({**CONFIG, "ws_url": f"ws://127.0.0.1:{port}"}, http)
            quotes = []
            with pytest.raises(ConnectionError):
                async for q in p.stream([("SPY", "SPY")]):
                    quotes.append(q)
    assert [(q.bid, q.ask, q.last) for q in quotes] == [
        (Decimal("741.0"), Decimal("741.1"), None),
        (Decimal("741.0"), Decimal("741.1"), Decimal("741.05")),
    ]


def test_quotes_need_a_valid_timestamp(provider):
    assert parse_alpaca_ws([{"T": "q", "S": "AAPL", "bp": 1, "ap": 2, "t": "bad"}]) == []
    assert parse_alpaca_ws([{"T": "q", "S": "AAPL", "bp": 1, "ap": 2}]) == []
    built = provider._build([("AAPL", "AAPL")], {"AAPL": {"bp": 1, "ap": 2}}, {"AAPL": {"p": 1.5}})
    assert built == {}
    built = provider._build([("AAPL", "AAPL")], {"AAPL": {"bp": 1, "ap": 2,
                                                         "t": "2026-11-10T15:00:00Z"}}, {})
    assert built["AAPL"].ts == datetime(2026, 11, 10, 15, 0, tzinfo=UTC)


def test_news_tags_are_unverified():
    """Alpaca's feed tags bare tickers from any exchange ("QQQ" on Questcorp Mining, CSE):
    the router checks each tag against the item's text."""
    assert AlpacaProvider.news_tags_unverified is True


@respx.mock
async def test_day_changes_from_snapshots(provider):
    """Shape of GET /v2/stocks/snapshots as answered in production (2026-11-19): a
    symbol it does not know is simply absent."""
    snap = {
        "AAPL": {
            "latestTrade": {"p": 349.23, "t": "2026-11-19T19:59:32.022194596Z"},
            "dailyBar": {"c": 349.36, "t": "2026-11-19T05:00:00Z"},
            "prevDailyBar": {"c": 352.3, "t": "2026-11-18T05:00:00Z"},
        },
        "BRK.B": {"dailyBar": {"c": 571.49, "t": "2026-11-19T05:00:00Z"},
                  "prevDailyBar": {"c": 0}},  # no previous close: left out
    }
    crypto = {"snapshots": {"BTC/USD": {
        "dailyBar": {"c": 62000, "t": "2026-11-19T00:00:00Z"},
        "prevDailyBar": {"c": 64000, "t": "2026-11-18T00:00:00Z"}}}}
    s = respx.get(f"{API}/v2/stocks/snapshots").respond(200, json=snap)
    c = respx.get(f"{API}/v1beta3/crypto/us/snapshots").respond(200, json=crypto)
    got = await provider.get_day_changes(
        [("AAPL", "AAPL"), ("BRK-B", "BRK.B"), ("ZZZ", "ZZZ"), ("BTC-USD", "BTC/USD")])
    assert s.calls.last.request.url.params["symbols"] == "AAPL,BRK.B,ZZZ"
    assert s.calls.last.request.url.params["feed"] == "iex"
    assert c.calls.last.request.url.params["symbols"] == "BTC/USD"
    assert sorted(got) == ["AAPL", "BTC-USD"]
    aapl = got["AAPL"]
    assert (aapl.last, aapl.prev_close) == (Decimal("349.36"), Decimal("352.3"))
    assert aapl.ts == datetime(2026, 11, 19, 19, 59, 32, 22194, tzinfo=UTC)
    assert got["BTC-USD"].change_pct == Decimal("-3.125")
    assert AlpacaProvider.day_change_chunk == 200 and AlpacaProvider.day_change_cost == 1


async def test_stream_burst_with_a_slow_consumer_is_coalesced_not_queued(monkeypatch):
    """Live 23/11 from the US open: the consumer (guard + cache write per tick) was slower
    than the burst, websockets' queue filled, reading paused, pongs went unread and the
    keepalive dropped the socket about once a minute. The socket is now drained by its own
    task: a slow consumer gets the latest merged quote per symbol, not the backlog."""
    import smtrading.marketdata.providers.alpaca as alpaca_mod
    from smtrading.marketdata.wscoalesce import PING_TIMEOUT_S

    n = 300
    opened: list[dict] = []
    real_connect = alpaca_mod.websockets.connect

    def connect(url, **kw):
        opened.append(kw)
        return real_connect(url, **kw)

    monkeypatch.setattr(alpaca_mod.websockets, "connect", connect)
    done = asyncio.Event()

    async def handler(ws):
        await ws.send('[{"T":"success","msg":"connected"}]')
        await ws.recv()
        await ws.send('[{"T":"success","msg":"authenticated"}]')
        await ws.recv()
        await ws.send('[{"T":"q","S":"SPY","bp":700,"ap":701,"t":"2026-11-23T14:30:00Z"}]')
        for i in range(1, n + 1):  # the opening burst: trades and quotes, one frame each
            await ws.send(f'[{{"T":"t","S":"SPY","p":{700 + i},"t":"2026-11-23T14:30:{i % 60:02d}Z"}},'
                          f'{{"T":"q","S":"QQQ","bp":{600 + i},"ap":{601 + i},'
                          f'"t":"2026-11-23T14:30:{i % 60:02d}Z"}}]')
        await done.wait()

    async with websockets.serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        async with httpx.AsyncClient() as http:
            p = AlpacaProvider({**CONFIG, "ws_url": f"ws://127.0.0.1:{port}"}, http)
            seen = []

            async def consume():
                async with contextlib.aclosing(p.stream([("SPY", "SPY"), ("QQQ", "QQQ")])) as qs:
                    async for q in qs:
                        seen.append(q)
                        await asyncio.sleep(0.01)  # slow consumer
                        latest = {s.symbol: s for s in seen}
                        if (latest.get("SPY") and latest["SPY"].last == 700 + n
                                and latest.get("QQQ") and latest["QQQ"].bid == 600 + n):
                            return latest

            latest = await asyncio.wait_for(consume(), 10)
            done.set()
    assert opened and opened[0]["ping_timeout"] == PING_TIMEOUT_S >= 60
    assert len(seen) < n  # coalesced: not every tick of the burst
    # the merge survives the coalescing: SPY keeps the quote's bid/ask under the last trade
    assert (latest["SPY"].bid, latest["SPY"].ask) == (Decimal(700), Decimal(701))
    assert latest["QQQ"].ask == Decimal(601 + n)


@respx.mock
async def test_bars_of_many_symbols_in_one_request(provider):
    """«Catalogo più grande»: the stock and crypto bars endpoints take a list of symbols; every page is read."""
    route = respx.get(f"{API}/v2/stocks/bars").mock(side_effect=[
        httpx.Response(200, json={"bars": {"AAPL": [{"t": "2026-11-02T05:00:00Z", "o": 1, "h": 2, "l": 1,
                                                     "c": 2, "v": 10}]},
                                  "next_page_token": "P2"}),
        httpx.Response(200, json={"bars": {"AAPL": [{"t": "2026-11-03T05:00:00Z", "o": 2, "h": 3, "l": 2,
                                                     "c": 3, "v": 11}],
                                           "BRK.B": [{"t": "2026-11-03T05:00:00Z", "o": 5, "h": 5, "l": 5,
                                                      "c": 5, "v": 1}]}}),
    ])
    crypto = respx.get(f"{API}/v1beta3/crypto/us/bars").respond(200, json={"bars": {"BTC/USD": [
        {"t": "2026-11-02T00:00:00Z", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1}]}})
    start, end = datetime(2026, 11, 1, tzinfo=UTC), datetime(2026, 11, 4, tzinfo=UTC)
    got = await provider.get_bars_many([("AAPL", "AAPL"), ("BRK-B", "BRK.B"), ("BTC-USD", "BTC/USD")],
                                       Timeframe.d1, start, end)
    assert route.calls[0].request.url.params["symbols"] == "AAPL,BRK.B"
    assert route.calls[1].request.url.params["page_token"] == "P2"
    assert crypto.calls.last.request.url.params["symbols"] == "BTC/USD"
    assert [b.close for b in got["AAPL"]] == [Decimal(2), Decimal(3)]
    assert [b.close for b in got["BRK-B"]] == [Decimal(5)] and len(got["BTC-USD"]) == 1
    assert provider.bars_batch >= 100


@respx.mock
async def test_daily_bars_sip_for_the_liquidity_check(provider):
    route = respx.get(f"{API}/v2/stocks/bars").respond(200, json={"bars": {}})
    now = datetime.now(UTC)
    await provider.daily_bars_sip({"AAPL": "AAPL"}, now - timedelta(days=30), now - timedelta(hours=1))
    params = route.calls.last.request.url.params
    assert params["feed"] == "sip" and params["timeframe"] == "1Day"


@respx.mock
async def test_daily_and_weekly_stock_bars_split_adjusted_intraday_raw(provider):
    """08/12/2026: Alpaca's default is `adjustment=raw`, so a split was a fake jump in the daily history. Daily and
    weekly stock bars are asked split-adjusted, as Yahoo's `Close` (not dividend-adjusted: `split`, not `all`);
    intraday bars stay raw (the live stream and quotes are raw, and Sestante's «barre1m» days already sent are)."""
    route = respx.get(f"{API}/v2/stocks/bars").respond(200, json={"bars": {}})
    crypto = respx.get(f"{API}/v1beta3/crypto/us/bars").respond(200, json={"bars": {}})
    start, end = datetime(2022, 1, 3, tzinfo=UTC), datetime(2022, 2, 3, tzinfo=UTC)
    for tf in (Timeframe.d1, Timeframe.w1):
        await provider.get_bars("AAPL", "AAPL", tf, start, end)
        assert route.calls.last.request.url.params["adjustment"] == "split"
    await provider.get_bars_many([("AAPL", "AAPL"), ("MSFT", "MSFT")], Timeframe.d1, start, end)
    assert route.calls.last.request.url.params["adjustment"] == "split"
    await provider.daily_bars_sip({"AAPL": "AAPL"}, start, end)
    assert route.calls.last.request.url.params["adjustment"] == "split"
    for tf in (Timeframe.m1, Timeframe.m5, Timeframe.m15, Timeframe.h1):
        await provider.get_bars("AAPL", "AAPL", tf, start, end)
        assert "adjustment" not in route.calls.last.request.url.params
    await provider.get_bars("BTC-USD", "BTC/USD", Timeframe.d1, start, end)  # crypto: no splits, no parameter
    assert "adjustment" not in crypto.calls.last.request.url.params


@respx.mock
async def test_news_content_only_with_the_connector_switch():
    """Benzinga's full article (`include_content`) only with the connector's `news_content` on (default off):
    otherwise the summary only."""
    route = respx.get(f"{API}/v1beta1/news").respond(200, json={"news": [{
        "id": 1, "headline": "Tesla cuts", "created_at": "2026-10-18T12:51:02Z", "summary": "Short",
        "content": "<p>Body</p>", "symbols": ["TSLA"], "source": "benzinga", "url": "https://b.com/1"}]})
    async with httpx.AsyncClient() as http:
        [n] = await AlpacaProvider(dict(CONFIG), http).get_news([("TSLA", "TSLA")], 5)
        assert "include_content" not in route.calls.last.request.url.params
        assert n.summary == "Short" and n.content is None
        [n] = await AlpacaProvider({**CONFIG, "news_content": "true"}, http).get_news([("TSLA", "TSLA")], 5)
        assert route.calls.last.request.url.params["include_content"] == "true"
        assert n.content == "<p>Body</p>"
    assert "news_content" in AlpacaProvider.optional_config_fields
