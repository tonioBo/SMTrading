"""Tolerant tools and tools per role (owner decision of 02/12), on the live fixture server.
The tolerant cases are the agents' real failing calls of the 14 days to 02/12
(mcp_audit_log), with the fixture's symbol and portfolio."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.agents.models import McpAuditLog
from smtrading.agents.service import assign_portfolio, create_agent
from smtrading.common.db import make_engine
from smtrading.marketdata.types import Bar
from smtrading.portfolios.models import Portfolio
from smtrading.seed import run_seed

D = Decimal
SYM = "BTC-USD"
NOW = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)


def _bars(n: int) -> list[Bar]:
    return [Bar(NOW - timedelta(days=n - i), D(100 + i), D(101 + i), D(99 + i), D(100 + i),
                D(10)) for i in range(n)]


@pytest.fixture
async def env(mcp_server, mcp_call, mcp_list_tools):
    engine = make_engine(mcp_server.db_url)
    async with AsyncSession(engine, expire_on_commit=False) as s:
        await run_seed(s)
        (await s.get(Portfolio, mcp_server.demo_id)).code = "DEM"
        await s.commit()
    await engine.dispose()
    mcp_server.qs.set_quote(SYM, D(49999), D(50001), D(50000))
    mcp_server.qs.set_bars(SYM, _bars(400))

    async def agent(name, permission="read"):
        engine = make_engine(mcp_server.db_url)
        async with AsyncSession(engine, expire_on_commit=False) as s:
            a, token = await create_agent(s, name)
            await assign_portfolio(s, a.id, mcp_server.demo_id, permission)
            await s.commit()
        await engine.dispose()
        return token

    async def call(tool, args=None, token=None):
        return await mcp_call(mcp_server.url, token or mcp_server.token, tool, args or {})

    async def tools(token=None):
        return set(await mcp_list_tools(mcp_server.url, token or mcp_server.token))

    return {"call": call, "agent": agent, "tools": tools, "server": mcp_server}


async def _audit(server, method):
    engine = make_engine(server.db_url)
    async with AsyncSession(engine) as s:
        rows = (await s.scalars(select(McpAuditLog).where(McpAuditLog.method == method)
                                .order_by(McpAuditLog.id))).all()
    await engine.dispose()
    return rows


# --- tolerant tools -----------------------------------------------------------------


async def test_get_quote_with_a_single_symbol(env):
    """PM 30/11: get_quote {"symbol": "COST"} (the tool takes `symbols`)."""
    err, out = await env["call"]("get_quote", {"symbol": SYM})
    assert not err and out[SYM]["last"] == "50000", out
    err, out = await env["call"]("get_quote", {"symbols": f"{SYM}, {SYM}"})
    assert not err and list(out) == [SYM], out


async def test_get_quote_without_symbols_says_what_and_shows_an_example(env):
    err, out = await env["call"]("get_quote", {})
    assert err and out["code"] == "INVALID_ORDER" and out["details"]["field"] == "symbols"
    assert out["message"].startswith("symbols is required")
    assert 'get_quote {"symbols": ["AAPL", "MSFT"]}' in out["message"]
    assert out["details"]["example"] == {"tool": "get_quote",
                                         "arguments": {"symbols": ["AAPL", "MSFT"]}}


async def test_get_indicators_flat_form_and_long_period(env):
    """PM 23-30/11: {"name": "rsi", "period": 4}, sma 200 with lookback 100 (row #30)."""
    args = {"symbol": SYM, "lookback": 100, "timeframe": "1d", "include_forming": False,
            "indicators": [{"name": "rsi", "period": 4}, {"name": "sma", "period": 200}]}
    err, out = await env["call"]("get_indicators", args)
    assert not err, out
    assert [s["key"] for s in out["specs"]] == ["rsi", "sma"]
    assert out["specs"][1]["params"] == {"period": 200} and len(out["sma"]) == 100
    assert out["sma"][-1] is not None
    assert "longest period (200)" in out["notes"][0]
    err, out = await env["call"]("get_indicators", {**args, "indicators": ["rsi", "sma_50"],
                                                    "timeframe": "1D"})
    assert not err and out["specs"][1]["params"] == {"period": 50}, out


async def test_get_indicators_empty_call(env):
    """PM 30/11: get_indicators {} (four times)."""
    err, out = await env["call"]("get_indicators", {})
    assert err and out["code"] == "INVALID_ORDER" and out["details"]["field"] == "symbol"
    assert "Example of a correct call: get_indicators" in out["message"]


async def test_list_orders_without_portfolio_and_with_open(env):
    """PM 01-02/12: list_orders {"status": ["pending", "queued"]} without portfolio_id;
    RM 02/12: status "accepted"; PM: status "open"."""
    err, out = await env["call"]("list_orders", {"status": ["pending", "queued"]})
    assert not err and out == [], out
    err, out = await env["call"]("list_orders", {"status": ["pending", "queued", "open"],
                                                 "portfolio_id": "dem"})
    assert not err and out == [], out
    err, out = await env["call"]("list_orders", {"status": ["held", "accepted"]})
    assert err and out["details"]["field"] == "status" and "open" in out["message"], out
    assert out["details"]["example"]["tool"] == "list_orders"


async def test_portfolio_code_and_a_mistyped_id(env):
    """RM 23/11 (row #16): the long id copied wrong; the code is accepted."""
    err, out = await env["call"]("get_risk_limits", {"portfolio_id": "DEM"})
    assert not err, out
    err, out = await env["call"]("get_risk_limits", {"portfolio": "dem"})
    assert not err, out
    bad = "37a697f0-ffd2-4aa7-8376-b9322ca6e66"
    err, out = await env["call"]("get_risk_limits", {"portfolio_id": bad})
    assert err and out["code"] == "INVALID_ORDER" and out["details"]["field"] == "portfolio_id"
    assert f"DEM = {env['server'].demo_id}" in out["message"], out
    assert out["details"]["your_portfolios"] == [
        {"code": "DEM", "portfolio_id": str(env["server"].demo_id)}]
    rows = await _audit(env["server"], "get_risk_limits")
    assert [r.outcome for r in rows] == ["ok", "ok", "INVALID_ORDER"]


async def test_quoted_number_and_case_insensitive_enum(env):
    """Quant 23/11: initial_cash "\\"10000\\"" (run_backtest, run_param_sweep)."""
    args = {"params": None, "symbols": [SYM], "to_date": "2026-11-20",
            "strategy": "buy_and_hold", "from_date": "2023-11-20", "timeframe": "1D",
            "initial_cash": '"10000"', "portfolio_id": str(env["server"].demo_id),
            "slippage_bps": None}
    err, out = await env["call"]("run_backtest", args)
    assert not err and out["status"] == "queued", out
    err, out = await env["call"]("preview_order", {
        "portfolio_id": "DEM", "symbol": SYM, "side": "BUY", "type": "Market",
        "qty": "0.01"})
    assert not err, out


async def test_an_ambiguous_order_stays_refused(env):
    """Tolerance never loosens order validation: a bracket without its levels is refused
    with the field, the reason and a correct example."""
    err, out = await env["call"]("place_bracket_order", {
        "portfolio_id": "DEM", "symbol": SYM, "side": "buy", "type": "limit", "qty": "1",
        "limit_price": "50000", "tif": "day", "valid_until": "2000-01-01T00:00:00Z"})
    assert err and out["code"].startswith("INVALID"), out
    assert out["details"]["field"] and "Example of a correct call: place_bracket_order" in (
        out["message"])
    err, out = await env["call"]("get_quote", {"symbol": [SYM, "ETH-USD"],
                                               "symbols": [SYM]})
    assert not err  # `symbols` given: the alias is not used


# --- tools per role -----------------------------------------------------------------


async def test_each_role_sees_its_tools(env):
    pm = await env["agent"]("Portfolio Manager")
    quant = await env["agent"]("Quant Researcher")
    ceo = await env["agent"]("CEO SMTrading")
    pm_tools, quant_tools, ceo_tools = (await env["tools"](pm), await env["tools"](quant),
                                        await env["tools"](ceo))
    everything = await env["tools"]()  # the fixture agent has no role: full catalog
    assert "place_order" in everything and "run_backtest_batch" in everything
    assert "get_quote" in pm_tools and "place_order" not in pm_tools
    assert "run_backtest" not in pm_tools and "send_telegram" not in pm_tools
    assert "run_backtest_batch" in quant_tools and "place_order" not in quant_tools
    assert "set_trading_halt" in ceo_tools and "run_backtest" not in ceo_tools
    assert pm_tools < everything


async def test_a_hidden_tool_answers_forbidden_and_is_audited(env):
    pm = await env["agent"]("Portfolio Manager", "trade")
    err, out = await env["call"]("place_order", {
        "portfolio_id": "DEM", "symbol": SYM, "side": "buy", "type": "market", "qty": "1"},
        token=pm)
    assert err and out["code"] == "FORBIDDEN", out
    assert "not available to your role (Portfolio Manager)" in out["message"]
    assert out["details"] == {"tool": "place_order", "role": "portfolio_manager"}
    rows = await _audit(env["server"], "place_order")
    assert [r.outcome for r in rows] == ["FORBIDDEN"]
    err, out = await env["call"]("get_quote", {"symbol": SYM}, token=pm)
    assert not err, out
