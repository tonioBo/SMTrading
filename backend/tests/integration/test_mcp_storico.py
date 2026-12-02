"""get_price_history and get_ticks on the live fixture server: read only, from the database."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.common.db import make_engine
from smtrading.seed import run_seed

SYM = "BTC-USD"
T = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)


@pytest.fixture
async def env(mcp_server, mcp_call):
    engine = make_engine(mcp_server.db_url)
    async with AsyncSession(engine, expire_on_commit=False) as s:
        await run_seed(s)
        for i in range(5):
            await s.execute(text(
                "INSERT INTO bars_1m (symbol, ts, open, high, low, close, volume, provider) "
                "VALUES (:s, :t, 1, 2, 0.5, 1.5, :v, :p)"),
                {"s": SYM, "t": T + timedelta(minutes=i), "v": None if i == 4 else 10,
                 "p": "ticks" if i == 4 else "alpaca"})
            await s.execute(text(
                "INSERT INTO price_ticks (symbol, ts, bid, ask, last, provider) VALUES (:s, :t, 1.25, 1.35, 1.3, 'kraken')"),
                {"s": SYM, "t": T + timedelta(seconds=10 * i)})
        await s.execute(text(
            "INSERT INTO bars_1d (symbol, day, ts, open, high, low, close, volume, provider) "
            "VALUES (:s, '2026-11-20', :t, 1, 2, 0.5, 1.5, 100, 'yahoo')"), {"s": SYM, "t": T.replace(hour=0)})
        await s.commit()
    await engine.dispose()

    async def call(tool, args=None):
        return await mcp_call(mcp_server.url, mcp_server.token, tool, args or {})

    return {"call": call, "qs": mcp_server.qs}


async def test_price_history_minutes_and_days(env):
    err, out = await env["call"]("get_price_history", {
        "symbol": "btc-usd", "timeframe": "1m", "from_ts": T.isoformat(), "to_ts": (T + timedelta(hours=1)).isoformat(),
        "limit": 3})
    assert not err, out
    assert out["symbol"] == SYM and out["truncated"] is True and len(out["bars"]) == 3
    assert out["bars"][0] == {"ts": T.isoformat(), "open": "1", "high": "2", "low": "0.5", "close": "1.5",
                              "volume": "10", "provider": "alpaca"}
    err, out = await env["call"]("get_price_history", {
        "symbol": SYM, "timeframe": "1m", "from_ts": T.isoformat(), "to_ts": (T + timedelta(hours=1)).isoformat()})
    assert out["bars"][-1]["provider"] == "ticks" and out["bars"][-1]["volume"] is None
    err, out = await env["call"]("get_price_history", {"symbol": SYM, "timeframe": "1d",
                                                       "from_ts": "2026-11-01", "to_ts": "2026-12-01"})
    assert not err and out["bars"][0]["day"] == "2026-11-20" and out["truncated"] is False


async def test_ticks_window_and_errors(env):
    err, out = await env["call"]("get_ticks", {"symbol": SYM, "from_ts": T.isoformat(),
                                              "to_ts": (T + timedelta(minutes=30)).isoformat()})
    assert not err and len(out["ticks"]) == 5
    assert out["ticks"][0] == {"ts": T.isoformat(), "bid": "1.25", "ask": "1.35", "last": "1.3", "volume": None,
                               "provider": "kraken"}
    err, out = await env["call"]("get_ticks", {"symbol": SYM, "from_ts": T.isoformat(),
                                              "to_ts": (T + timedelta(minutes=61)).isoformat()})
    assert err and out["code"] == "INVALID_ORDER"
    err, out = await env["call"]("get_price_history", {"symbol": SYM, "timeframe": "5m"})
    assert err and out["details"]["field"] == "timeframe"
    err, out = await env["call"]("get_price_history", {"symbol": "NOPE-XYZ", "timeframe": "1d"})
    assert err and out["code"] == "SYMBOL_NOT_FOUND"
    err, out = await env["call"]("get_ticks", {"symbol": SYM, "limit": 6000})
    assert err and out["code"] == "INVALID_ORDER"
