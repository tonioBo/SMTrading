"""The `day_trade` flag of the MCP order tools and the day budget in get_risk_limits.

`day_trade=true` is accepted only on a portfolio with `intraday_enabled` and only on a
buy; elsewhere INVALID_ORDER (field day_trade) and nothing is stored. get_risk_limits
shows `day_trading` only for a portfolio in day mode. Day trades on AAPL (a session
market: filled or queued depending on the hour); BTC-USD (CRYPTO, no session) is refused."""

from decimal import Decimal

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.common.db import make_engine
from smtrading.engine.models import Order
from smtrading.portfolios.models import Portfolio
from smtrading.seed import run_seed

D = Decimal
SYM = "AAPL"
CRYPTO = "BTC-USD"
LIVE = ("filled", "queued", "pending")


class _Db:
    def __init__(self, url: str) -> None:
        self.engine = make_engine(url)

    async def __aenter__(self) -> AsyncSession:
        self.session = AsyncSession(self.engine, expire_on_commit=False)
        return self.session

    async def __aexit__(self, *exc) -> None:
        await self.session.close()
        await self.engine.dispose()


@pytest.fixture
async def env(mcp_server, mcp_call):
    qs = mcp_server.qs
    qs.set_fx("EUR", "USD", D("1.25"))
    qs.set_quote(SYM, D(200), D(200), D(200))
    qs.set_quote(CRYPTO, D(50000), D(50000), D(50000))
    async with _Db(mcp_server.db_url) as s:
        await run_seed(s)
        await s.commit()

    async def call(tool, args=None):
        return await mcp_call(mcp_server.url, mcp_server.token, tool, args or {})

    async def day_mode(**values):
        async with _Db(mcp_server.db_url) as s:
            await s.execute(update(Portfolio).where(Portfolio.id == mcp_server.demo_id)
                            .values(intraday_enabled=True, intraday_timeframes=["15m"],
                                    **values))
            await s.commit()

    async def orders():
        async with _Db(mcp_server.db_url) as s:
            return list(await s.scalars(
                select(Order).where(Order.portfolio_id == mcp_server.demo_id)))

    return {"call": call, "pid": str(mcp_server.demo_id), "day_mode": day_mode,
            "orders": orders}


def _args(env, **kw):
    return {"portfolio_id": env["pid"], "symbol": SYM, "side": "buy", "type": "limit",
            "limit_price": "200", "qty": "1", **kw}


def _bracket(env, **kw):
    return {"portfolio_id": env["pid"], "symbol": SYM, "side": "buy", "qty": "1",
            "type": "limit", "limit_price": "200", "take_profit": "220", "stop_loss": "190",
            **kw}


@pytest.mark.parametrize("tool", ["place_order", "place_bracket_order", "preview_order"])
async def test_day_trade_refused_outside_day_mode(env, tool):
    args = _bracket(env, day_trade=True) if tool == "place_bracket_order" else _args(
        env, day_trade=True)
    is_error, err = await env["call"](tool, args)
    assert is_error, err
    assert err["code"] == "INVALID_ORDER"
    assert err["details"]["field"] == "day_trade"
    assert "get_risk_limits" in err["message"]
    assert await env["orders"]() == []


async def test_without_the_flag_nothing_changes(env):
    is_error, o = await env["call"]("place_order", _args(env))
    assert not is_error, o
    assert o["status"] in LIVE and o["day_trade"] is False


async def test_day_trade_buy_accepted_in_day_mode(env):
    await env["day_mode"]()
    is_error, o = await env["call"]("place_order", _args(env, day_trade=True))
    assert not is_error, o
    assert o["day_trade"] is True and o["status"] in LIVE
    [stored] = await env["orders"]()
    assert stored.day_trade is True


async def test_day_trade_bracket_marks_the_entry(env):
    await env["day_mode"]()
    is_error, orders = await env["call"]("place_bracket_order", _bracket(env, day_trade=True))
    assert not is_error, orders
    entry, tp, sl = orders
    assert entry["day_trade"] is True
    assert (tp["role"], sl["role"]) == ("take_profit", "stop_loss")


@pytest.mark.parametrize("tool", ["place_order", "preview_order"])
async def test_day_trade_refused_on_crypto(env, tool):
    """No session close on crypto (nor FX): a day trade is refused, nothing stored."""
    await env["day_mode"]()
    is_error, r = await env["call"](tool, _args(env, symbol=CRYPTO, limit_price="50000",
                                                 qty="0.1", day_trade=True))
    if tool == "preview_order":
        assert not is_error and r["ok"] is False and r["code"] == "INVALID_ORDER"
        assert "session" in r["message"]
    else:
        assert is_error and r["code"] == "INVALID_ORDER"
        assert r["details"]["field"] == "day_trade"
    assert await env["orders"]() == []


async def test_day_trade_sell_refused(env):
    await env["day_mode"]()
    is_error, err = await env["call"]("place_order", _args(env, side="sell", day_trade=True))
    assert is_error and err["code"] == "INVALID_ORDER"
    assert err["details"]["field"] == "day_trade"
    assert await env["orders"]() == []


async def test_preview_runs_the_day_checks(env):
    await env["day_mode"](max_day_trades_5d=0)
    is_error, r = await env["call"]("preview_order", _args(env, day_trade=True))
    assert not is_error, r
    assert r["ok"] is False and r["code"] == "DAY_TRADE_LIMIT"
    # 01/12: in day mode a buy without the flag is a day trade too (same checks)
    is_error, r = await env["call"]("preview_order", _args(env))
    assert not is_error and r["ok"] is False and r["code"] == "DAY_TRADE_LIMIT"
    is_error, r = await env["call"]("preview_order", _args(env, side="sell"))
    assert not is_error and r.get("code") != "DAY_TRADE_LIMIT"


async def test_unflagged_buy_in_day_mode_is_stored_as_day_trade(env):
    await env["day_mode"]()
    is_error, o = await env["call"]("place_order", _args(env, day_trade=False))
    assert not is_error, o
    assert o["day_trade"] is True
    [stored] = await env["orders"]()
    assert stored.day_trade is True


async def test_risk_limits_show_the_day_budget_only_in_day_mode(env):
    is_error, r = await env["call"]("get_risk_limits", {"portfolio_id": env["pid"]})
    assert not is_error, r
    assert "day_trading" not in r

    await env["day_mode"](max_day_trades_5d=2, day_close_minutes=10)
    is_error, r = await env["call"]("get_risk_limits", {"portfolio_id": env["pid"]})
    assert not is_error, r
    day = r["day_trading"]
    assert day["timeframes"] == ["15m"]
    assert day["max_day_trades_5d"] == 2
    assert day["used_5d"] == 0 and day["pending"] == 0 and day["available"] == 2
    assert day["frees_on"] is None
    assert D(day["day_leverage"]) == D(1)
    assert day["day_positions"] == {}
    assert day["safety_close_minutes"] == 10
    assert day["market"] == "NYSE"
    assert set(day) >= {"session_close", "minutes_to_close", "broker_buying_power_usd"}


async def test_risk_limits_without_a_cap(env):
    """No cap: available null."""
    await env["day_mode"]()
    _, r = await env["call"]("get_risk_limits", {"portfolio_id": env["pid"]})
    day = r["day_trading"]
    assert day["max_day_trades_5d"] is None and day["available"] is None
    assert day["day_positions"] == {}
