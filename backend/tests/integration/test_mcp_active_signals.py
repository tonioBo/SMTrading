"""get_active_signals on the live fixture server: the cached «Segnali» answer limited to the agent's
portfolios, entries and exits only, counts per portfolio, the portfolio code accepted, a foreign
portfolio FORBIDDEN, the role map (Notifier: not available)."""

import json
import uuid
from datetime import UTC, datetime
from decimal import Decimal

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.admin.routes_signals import CACHE_KEY, KEEP_S
from smtrading.agents.service import create_agent
from smtrading.common.db import make_engine
from smtrading.portfolios.models import Portfolio
from smtrading.portfolios.service import create_portfolio


def _sym(symbol, *, entry=False, held=False, exit_=False, open_entry=False):
    return {"symbol": symbol, "last": "100", "indicator": "RSI 14", "value_closed": "28",
            "value_now": "27", "threshold": "30", "direction": "below", "distance": "-3",
            "triggered_closed": entry, "triggered_now": entry, "as_of": "2026-12-04T21:00:00+00:00",
            "position": {"qty": "5", "avg_price": "90"} if held else None, "open_entry": open_entry,
            "exit": {"rule": "RSI 14 sopra 70", "value": "72", "threshold": "70", "distance": "-2",
                     "triggered": exit_} if held else None, "filters": []}


def _body(demo_id, other_id):
    strategies = [
        {"ref": "STR-001", "name": "Rimbalzo", "type": "rsi_reversion", "params": {}, "timeframe": "1d",
         "status": "ok", "intraday": False,
         "symbols": [_sym("AAPL", entry=True), _sym("MSFT"), _sym("NVDA", held=True, exit_=True)]},
        {"ref": "STR-002", "name": "Incompleta", "type": None, "params": {}, "timeframe": None,
         "status": "dati incompleti", "intraday": False, "symbols": []},
    ]
    return {"as_of": datetime.now(UTC).isoformat(), "portfolios": [
        {"portfolio_id": str(demo_id), "portfolio_name": "Demo", "strategies": strategies},
        {"portfolio_id": str(other_id), "portfolio_name": "Altro", "strategies": strategies[:1]},
    ]}


async def test_active_signals(mcp_server, mcp_call, redis_url):
    engine = make_engine(mcp_server.db_url)
    async with AsyncSession(engine, expire_on_commit=False) as s:
        (await s.get(Portfolio, mcp_server.demo_id)).code = "DEM"
        other = await create_portfolio(s, name="Altro", initial_cash=Decimal(1000))
        _, notifier = await create_agent(s, "Notifier")
        await s.commit()
    await engine.dispose()
    redis = Redis.from_url(redis_url)
    await redis.set(CACHE_KEY, json.dumps(_body(mcp_server.demo_id, other.id)), ex=KEEP_S)
    try:
        err, out = await mcp_call(mcp_server.url, mcp_server.token, "get_active_signals", {})
        assert not err, out
        [p] = out["portfolios"]  # only the agent's portfolio
        assert (p["code"], p["strategies"], p["not_evaluated"], p["symbols_watched"], p["signals_now"]) == \
            ("DEM", 2, 1, 3, 2)
        exit_, entry = p["signals"]  # exits first
        assert (exit_["side"], exit_["symbol"], exit_["held"], exit_["qty"]) == ("exit", "NVDA", True, "5")
        assert (entry["side"], entry["symbol"], entry["strategy_id"], entry["value"], entry["threshold"],
                entry["on"], entry["held"]) == ("entry", "AAPL", "STR-001", "27", "30", "forming bar", False)

        err, by_code = await mcp_call(mcp_server.url, mcp_server.token, "get_active_signals",
                                      {"portfolio": "dem"})
        assert not err and by_code["portfolios"] == out["portfolios"]
        err, forbidden = await mcp_call(mcp_server.url, mcp_server.token, "get_active_signals",
                                        {"portfolio_id": str(other.id)})
        assert err and forbidden["code"] == "FORBIDDEN"
        err, _ = await mcp_call(mcp_server.url, mcp_server.token, "get_active_signals",
                                   {"portfolio_id": str(uuid.uuid4())})
        assert err
        err, role = await mcp_call(mcp_server.url, notifier, "get_active_signals", {})
        assert err and role["code"] == "FORBIDDEN"
    finally:
        await redis.delete(CACHE_KEY)
        await redis.aclose()


async def test_a_portfolio_without_strategies_answers_without_market_data(mcp_server, mcp_call, redis_url):
    """No answer cached and no strategy in the agent's portfolio (the Laboratorio without lab
    strategies): the answer is empty at once, without reading any market data, even when
    another portfolio has approved strategies (their computation is not the caller's)."""
    from smtrading.activity.models import Decision
    from smtrading.instruments.models import AssetClass, Instrument

    engine = make_engine(mcp_server.db_url)
    async with AsyncSession(engine, expire_on_commit=False) as s:
        if await s.get(Instrument, "AAPL") is None:
            s.add(Instrument(symbol="AAPL", name="Apple", asset_class=AssetClass.us_equity,
                             market="NASDAQ", currency="USD"))
        other = await create_portfolio(s, name="Altro", initial_cash=Decimal(1000))
        s.add(Decision(agent_id=mcp_server.agent_id, kind="strategy", summary="Rimbalzo",
                       symbols=["AAPL"], portfolio_id=other.id,
                       details={"ref": "STR-001", "status": "approvata", "strategy": "rsi_reversion",
                                "timeframe": "1d", "params": {"period": 2, "buy_below": 10,
                                                              "sell_above": 70}}))
        await s.commit()
    await engine.dispose()
    reads = []

    async def no_bars(*a, **k):
        reads.append(("bars", a))
        raise AssertionError("market data read")

    async def no_quotes(*a, **k):
        reads.append(("quotes", a))
        raise AssertionError("market data read")

    mcp_server.qs.get_bars, mcp_server.qs.get_quotes = no_bars, no_quotes
    redis = Redis.from_url(redis_url)
    await redis.delete(CACHE_KEY)
    try:
        err, out = await mcp_call(mcp_server.url, mcp_server.token, "get_active_signals",
                                  {"portfolio_id": str(mcp_server.demo_id)})
        assert not err, out
        assert out["portfolios"] == [] and out["as_of"] and reads == []
        assert await redis.get(CACHE_KEY) is None  # nothing computed
    finally:
        await redis.delete(CACHE_KEY)
        await redis.aclose()


async def test_a_slow_computation_answers_computing_and_fills_the_cache(mcp_server, mcp_call, redis_url,
                                                                        monkeypatch):
    """06/12/2026: a cold cache computed every portfolio's signals while the agent waited (18-47 s),
    past the about 10 s Paperclip limit on a tool call, which drops all the agent's tools. The tool
    now waits at most WAIT_S: then it answers `computing` while the computation (one, shared) goes
    on in the background and fills the cache, so the next call gets the signals at once."""
    import asyncio
    import time

    from smtrading.admin import routes_signals
    from smtrading.mcp import tools_signals
    from smtrading.signals.service import StrategySignal, SymbolSignal

    demo_id, calls = mcp_server.demo_id, 0

    async def slow(session, router_, now):
        nonlocal calls
        calls += 1
        await asyncio.sleep(6.0)
        return [StrategySignal(demo_id, "Demo", "STR-001", "Rimbalzo", "rsi_reversion", {}, "1d", "ok", [
            SymbolSignal("AAPL", last=Decimal(100), indicator="RSI 14", value_now=Decimal(27),
                         threshold=Decimal(30), direction="below", distance=Decimal(-3),
                         triggered_closed=True, triggered_now=True)])]

    async def with_strategies(session, now=None):
        return {demo_id}

    monkeypatch.setattr(routes_signals, "strategy_signals", slow)
    monkeypatch.setattr(tools_signals, "portfolios_with_strategies", with_strategies)
    monkeypatch.setattr(tools_signals, "WAIT_S", 0.3)
    redis = Redis.from_url(redis_url)
    await redis.delete(CACHE_KEY)
    try:
        t0 = time.monotonic()
        err, out = await mcp_call(mcp_server.url, mcp_server.token, "get_active_signals", {})
        assert not err, out
        assert time.monotonic() - t0 < 4  # did not wait for the 6 s computation (a call costs ~1.5 s here)
        assert out["computing"] is True and out["portfolios"] == [] and "minuto" in out["note"]
        # a second call during the computation: `computing` again, no second computation
        err, again = await mcp_call(mcp_server.url, mcp_server.token, "get_active_signals", {})
        assert not err and again["computing"] is True and calls == 1
        deadline = time.monotonic() + 15
        while await redis.get(CACHE_KEY) is None:  # the background computation fills the cache
            assert time.monotonic() < deadline, "the background computation did not fill the cache"
            await asyncio.sleep(0.1)
        err, done = await mcp_call(mcp_server.url, mcp_server.token, "get_active_signals", {})
        assert not err and "computing" not in done, done
        [p] = done["portfolios"]
        assert [(s["side"], s["symbol"]) for s in p["signals"]] == [("entry", "AAPL")]
        assert calls == 1
    finally:
        await redis.delete(CACHE_KEY)
        await redis.aclose()


async def test_a_computation_within_the_wait_answers_the_signals(mcp_server, mcp_call, redis_url, monkeypatch):
    """A cold cache computed within WAIT_S: the signals in the same call, as before."""
    from smtrading.admin import routes_signals
    from smtrading.mcp import tools_signals
    from smtrading.signals.service import StrategySignal

    demo_id = mcp_server.demo_id

    async def quick(session, router_, now):
        return [StrategySignal(demo_id, "Demo", "STR-001", "Rimbalzo", "rsi_reversion", {}, "1d", "ok", [])]

    async def with_strategies(session, now=None):
        return {demo_id}

    monkeypatch.setattr(routes_signals, "strategy_signals", quick)
    monkeypatch.setattr(tools_signals, "portfolios_with_strategies", with_strategies)
    redis = Redis.from_url(redis_url)
    await redis.delete(CACHE_KEY)
    try:
        err, out = await mcp_call(mcp_server.url, mcp_server.token, "get_active_signals", {})
        assert not err and "computing" not in out, out
        [p] = out["portfolios"]
        assert p["strategies"] == 1 and p["signals"] == []
    finally:
        await redis.delete(CACHE_KEY)
        await redis.aclose()
