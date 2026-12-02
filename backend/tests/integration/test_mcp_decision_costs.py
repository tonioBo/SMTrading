"""get_decision_costs and get_target_cost_check on the live fixture server (read only, never blocking)."""

import uuid
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.common.config import get_settings
from smtrading.common.db import make_engine
from smtrading.paperclip.models import AgentCostDay
from smtrading.portfolios.service import create_portfolio
from smtrading.risk.models import EquitySnapshot, SnapshotKind
from smtrading.seed import run_seed

D = Decimal


@pytest.fixture
async def env(mcp_server, mcp_call):
    engine = make_engine(mcp_server.db_url)
    async with AsyncSession(engine, expire_on_commit=False) as s:
        await run_seed(s)
        await s.commit()

    async def call(tool, args=None):
        return await mcp_call(mcp_server.url, mcp_server.token, tool, args or {})

    yield {"call": call, "qs": mcp_server.qs, "engine": engine, "demo": mcp_server.demo_id}
    await engine.dispose()


def _snap(pid, at: datetime, equity: str) -> EquitySnapshot:
    return EquitySnapshot(portfolio_id=pid, ts=at, kind=SnapshotKind.periodic, equity_eur=D(equity), cash_eur=D(equity),
                          exposure_eur=D(0), margin_used_eur=D(0))


async def _history(env) -> uuid.UUID:
    """Snapshots and costs over the last days; returns a portfolio the agent cannot read."""
    zone = ZoneInfo(get_settings().tz)
    today = datetime.now(zone).date()

    def at(days_ago: int, hour: int) -> datetime:
        return datetime.combine(today - timedelta(days=days_ago), time(hour), zone)

    pid = env["demo"]
    async with AsyncSession(env["engine"], expire_on_commit=False) as s:
        other = await create_portfolio(s, name="Altro", initial_cash=D(5000))
        s.add_all([_snap(pid, at(3, 12), "1000"), _snap(pid, at(2, 12), "1010"), _snap(pid, at(2, 20), "1020"),
                   _snap(pid, at(1, 12), "1015"),
                   # today, after the fixture's initial deposit of 100000: a flow, not a gain
                   _snap(pid, datetime.now(UTC) + timedelta(minutes=1), "101018"),
                   _snap(other.id, at(2, 12), "5000"), _snap(other.id, at(1, 12), "9000")])
        s.add_all([
            AgentCostDay(day=today - timedelta(days=10), paperclip_agent_id="a", paperclip_agent_name="CEO",
                         api_usd=D(99), runs=1),
            AgentCostDay(day=today - timedelta(days=1), paperclip_agent_id="a", paperclip_agent_name="CEO",
                         api_usd=D(2), subscription_usd=D(1), other_usd=D("0.5"), runs=3),
            AgentCostDay(day=today, paperclip_agent_id="b", paperclip_agent_name="Risk Manager", api_usd=D("1.5"),
                         runs=1)])
        await s.commit()
    return other.id


async def test_listed(mcp_server, mcp_list_tools):
    assert {"get_decision_costs", "get_target_cost_check"} <= set(await mcp_list_tools(mcp_server.url, mcp_server.token))


async def test_decision_costs(env):
    await _history(env)
    env["qs"].set_fx("USD", "EUR", D("0.8"))
    err, out = await env["call"]("get_decision_costs", {"days": 3})
    assert not err, out
    assert out["days"] == 3
    c = out["costs"]
    assert c["total_usd"] == "5" and c["api_usd"] == "3.5" and c["subscription_usd"] == "1"
    assert c["other_usd"] == "0.5" and c["runs"] == 4
    assert [d["usd"] for d in c["by_day"]] == ["3.5", "1.5"]
    assert [(a["agent"], a["usd"], a["api_usd"], a["runs"]) for a in c["by_agent"]] == [
        ("CEO", "3.5", "2", 3), ("Risk Manager", "1.5", "1.5", 1)]
    [p] = out["portfolios"]  # only the portfolios the agent can read
    assert p["portfolio_id"] == str(env["demo"]) and p["start_eur"] == "1000" and p["end_eur"] == "101018"
    assert p["flows_eur"] == "100000" and p["change_eur"] == "18"
    assert [d["change_eur"] for d in p["by_day"]] == ["20", "-5", "3"]
    t = out["totals"]
    assert t["cost_usd"] == "5" and t["cost_eur"] == "4" and t["result_eur"] == "18"
    assert t["result_after_cost_eur"] == "14" and t["cost_usd_per_eur_result"] == "0.28"
    assert t["pace_days"] == 2 and t["yearly_cost_usd_at_pace"] == "912.5"
    assert "no advice" in out["note"]


async def test_decision_costs_one_portfolio(env):
    other = await _history(env)
    err, out = await env["call"]("get_decision_costs", {"days": 3, "portfolio": str(env["demo"])})
    assert not err, out
    assert len(out["portfolios"]) == 1 and out["totals"]["usd_eur_rate"] is None  # no USD/EUR rate in the fake
    err, out = await env["call"]("get_decision_costs", {"portfolio": str(other)})
    assert err and out["code"] == "FORBIDDEN"
    err, out = await env["call"]("get_decision_costs", {"portfolio": "NONE"})
    assert err and out["code"] == "NOT_FOUND"


async def test_decision_costs_without_data(env):
    err, out = await env["call"]("get_decision_costs")
    assert not err, out
    assert out["days"] == 30 and out["costs"]["total_usd"] == "0" and out["costs"]["by_day"] == []
    assert out["portfolios"][0]["change_eur"] is None and out["totals"]["result_eur"] is None
    assert out["totals"]["yearly_cost_usd_at_pace"] is None


@pytest.mark.parametrize("days", [0, 366, "abc"])
async def test_decision_costs_bad_days(env, days):
    err, out = await env["call"]("get_decision_costs", {"days": days})
    assert err and out["code"] == "INVALID_ORDER"


async def test_rule_cost_check_equity_with_quote(env):
    env["qs"].set_quote("AAPL", D("99.95"), D("100.05"), D(100))
    err, out = await env["call"]("get_target_cost_check", {"symbol": "AAPL", "broker": "alpaca", "target_pct": 0.25,
                                                         "stop_pct": "0.2"})
    assert not err, out
    assert out["broker"] == "Alpaca" and out["asset_class"] == "us_equity" and out["commission_pct_per_side"] == "0"
    assert out["spread_source"] == "quote" and out["spread_pct"] == "0.1000"
    assert out["round_trip_cost_pct"] == "0.1000" and out["target_over_cost"] == "2.50"
    assert out["stop_over_cost"] == "2.00" and out["below_3x_costs"] is True


async def test_rule_cost_check_crypto_default_spread(env):
    err, out = await env["call"]("get_target_cost_check", {"symbol": "ETH-USD", "broker": "alpaca_paper",
                                                         "target_pct": "0.5", "stop_pct": "0.3"})
    assert not err, out
    assert out["commission_pct_per_side"] == "0.25" and out["spread_source"] == "default"
    assert out["round_trip_cost_pct"] == "0.6000" and out["below_3x_costs"] is True
    assert "never blocks" in out["note"]


@pytest.mark.parametrize("args", [{"broker": "ibkr"}, {"target_pct": 0}, {"stop_pct": -1}, {"target_pct": "x"}])
async def test_rule_cost_check_validation(env, args):
    err, out = await env["call"]("get_target_cost_check", {"symbol": "AAPL", "broker": "alpaca", "target_pct": "1",
                                                         "stop_pct": "0.5", **args})
    assert err and out["code"] == "INVALID_ORDER"
