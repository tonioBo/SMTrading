"""«Storico dei prezzi» (03/12/2026): the price history's own feed of Alpaca's US stock bars, only inside its passes
(`smtrading.storico.context`), with the fallback to IEX when the data plan refuses it, and every page counted."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import respx

import smtrading.marketdata.providers  # noqa: F401
from smtrading.marketdata.providers.alpaca import AlpacaProvider
from smtrading.marketdata.types import Timeframe
from smtrading.storico import context

FIX = Path(__file__).parents[2] / "fixtures" / "marketdata"
API = "https://data.alpaca.markets"
CONFIG = {"key_id": "KID", "secret_key": "SEC"}
OLD = (datetime(2022, 1, 3, 9, tzinfo=UTC), datetime(2022, 1, 3, 10, tzinfo=UTC))


def fixture(name: str) -> str:
    return (FIX / name).read_text()


@respx.mock
async def test_a_pass_uses_its_own_feed_and_counts_pages():
    route = respx.get(f"{API}/v2/stocks/bars").mock(side_effect=[
        httpx.Response(200, text=fixture("alpaca_stock_bars.json")),
        httpx.Response(200, text=fixture("alpaca_stock_bars_page2.json")),
        httpx.Response(200, json={"bars": {}}),
        httpx.Response(200, json={"bars": {}}),
    ])
    async with httpx.AsyncClient() as http:
        p = AlpacaProvider(dict(CONFIG), http)  # no "historical_feed" on the connector (Sestante «barre1m»: IEX)
        ctx = context.HistoryContext(feed="sip")
        with context.use(ctx):
            bars = await p.get_bars("AAPL", "AAPL", Timeframe.m1, *OLD)
            assert [c.request.url.params["feed"] for c in route.calls] == ["sip", "sip"]
            assert len(bars) == 3 and ctx.take() == {"alpaca": 2}
            now = datetime.now(UTC)  # the last 15 minutes: never the free SIP
            await p.get_bars("AAPL", "AAPL", Timeframe.m1, now - timedelta(hours=1), now)
            assert route.calls.last.request.url.params["feed"] == "iex"
        await p.get_bars("AAPL", "AAPL", Timeframe.m1, *OLD)  # outside the pass: the connector's feed
        assert route.calls.last.request.url.params["feed"] == "iex"


@respx.mock
async def test_iex_chosen_for_the_price_history():
    route = respx.get(f"{API}/v2/stocks/bars").respond(200, json={"bars": {}})
    async with httpx.AsyncClient() as http:
        p = AlpacaProvider({**CONFIG, "historical_feed": "sip"}, http)
        with context.use(context.HistoryContext(feed="iex")):
            await p.get_bars("AAPL", "AAPL", Timeframe.m1, *OLD)
        assert route.calls.last.request.url.params["feed"] == "iex"


@respx.mock
@pytest.mark.parametrize("status", [403, 422])
async def test_sip_refused_falls_back_to_iex_for_the_rest_of_the_pass(status, caplog):
    route = respx.get(f"{API}/v2/stocks/bars").mock(side_effect=[
        httpx.Response(status, text='{"message":"subscription does not permit querying recent SIP data"}'),
        httpx.Response(200, text=fixture("alpaca_stock_bars.json")),
        httpx.Response(200, text=fixture("alpaca_stock_bars_page2.json")),
        httpx.Response(200, json={"bars": {}}),
    ])
    async with httpx.AsyncClient() as http:
        p = AlpacaProvider(dict(CONFIG), http)
        ctx = context.HistoryContext(feed="sip")
        with context.use(ctx):
            bars = await p.get_bars("AAPL", "AAPL", Timeframe.m1, *OLD)
            await p.get_bars("AAPL", "AAPL", Timeframe.m1, *OLD)
    assert [c.request.url.params["feed"] for c in route.calls] == ["sip", "iex", "iex", "iex"]
    assert len(bars) == 3
    assert ctx.feed_refused and str(status) in ctx.feed_refused
    assert "refused the sip feed" in caplog.text


@respx.mock
async def test_a_403_outside_the_price_history_is_still_an_invalid_key():
    respx.get(f"{API}/v2/stocks/bars").respond(403, text="forbidden")
    async with httpx.AsyncClient() as http:
        p = AlpacaProvider({**CONFIG, "historical_feed": "sip"}, http)
        with pytest.raises(RuntimeError, match="chiave non valida"):
            await p.get_bars("AAPL", "AAPL", Timeframe.m1, *OLD)


@respx.mock
async def test_many_symbols_paginated_in_a_pass():
    def bar(t, c):
        return {"t": t, "o": c, "h": c, "l": c, "c": c, "v": 5}

    page = {"bars": {"AAPL": [bar("2022-01-03T09:00:00Z", 1)], "MSFT": [bar("2022-01-03T09:00:00Z", 2)]},
            "next_page_token": "T2"}
    last = {"bars": {"MSFT": [bar("2022-01-03T09:01:00Z", 3)]}, "next_page_token": None}
    route = respx.get(f"{API}/v2/stocks/bars").mock(side_effect=[
        httpx.Response(200, json=page), httpx.Response(200, json=last)])
    async with httpx.AsyncClient() as http:
        p = AlpacaProvider(dict(CONFIG), http)
        ctx = context.HistoryContext(feed="sip")
        with context.use(ctx):
            got = await p.get_bars_many([("AAPL", "AAPL"), ("MSFT", "MSFT")], Timeframe.m1,
                                        datetime(2022, 1, 3, 9, tzinfo=UTC), datetime(2022, 1, 10, tzinfo=UTC))
    assert route.calls[0].request.url.params["symbols"] == "AAPL,MSFT"
    assert route.calls[1].request.url.params["page_token"] == "T2"
    assert route.calls[1].request.url.params["feed"] == "sip"
    assert len(got["AAPL"]) == 1 and len(got["MSFT"]) == 2 and ctx.take() == {"alpaca": 2}


async def test_pace_and_deadline():
    t = [0.0]
    slept: list[float] = []

    async def sleep(s):
        slept.append(s)
        t[0] += s

    ctx = context.HistoryContext(per_min=10, max_s=100, sleep=sleep, clock=lambda: t[0])
    await ctx.pace(6)
    await ctx.pace(4)
    assert slept == []
    t[0] += 5
    await ctx.pace(3)  # 13 in the last minute: wait until the first 6 are a minute old
    assert slept == [55] and not ctx.expired()
    t[0] += 50
    assert ctx.expired()
