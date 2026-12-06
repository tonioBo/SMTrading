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
