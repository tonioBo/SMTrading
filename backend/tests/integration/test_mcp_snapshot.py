"""E20 «fotografia del giro»: get_snapshot gives in one call what the agents read every cycle with
the single tools (portfolios, positions, risk limits, halts, open orders, triggered alerts, recent
decisions and team rules, activity feed, market status), the same data through the same functions
and the same permissions; one section that fails or is slow is «non disponibile» alone; the last
controlled run's reasons (E19) when there is one."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.agents import service as agents
from smtrading.common.db import make_engine
from smtrading.engine.models import Order, OrderSide, OrderStatus, OrderType
from smtrading.giri.models import Giro
from smtrading.portfolios.service import create_portfolio
from smtrading.risk.settings import set_kill_switch


async def _setup(mcp_server):
    engine = make_engine(mcp_server.db_url)
    async with AsyncSession(engine, expire_on_commit=False) as s:
        from smtrading.instruments.models import AssetClass, Instrument

        for sym in ("AAPL", "MSFT"):
            if await s.get(Instrument, sym) is None:
                s.add(Instrument(symbol=sym, name=sym, asset_class=AssetClass.us_equity, market="NASDAQ",
                                 currency="USD"))
        await s.flush()
        other = await create_portfolio(s, name="Altro", initial_cash=Decimal(1000))
        s.add(Order(portfolio_id=mcp_server.demo_id, symbol="AAPL", side=OrderSide.buy, type=OrderType.limit,
                    qty=Decimal(1), limit_price=Decimal(100), status=OrderStatus.pending, role="entry"))
        s.add(Order(portfolio_id=other.id, symbol="MSFT", side=OrderSide.buy, type=OrderType.limit,
                    qty=Decimal(1), limit_price=Decimal(100), status=OrderStatus.pending, role="entry"))
        await set_kill_switch(s, True)
        _, notifier = await agents.create_agent(s, "Notifier")
        await s.commit()
    await engine.dispose()
    return other, notifier


async def test_snapshot_matches_the_single_tools(mcp_server, mcp_call):
    other, notifier = await _setup(mcp_server)
    url, token, pid = mcp_server.url, mcp_server.token, str(mcp_server.demo_id)
    err, snap = await mcp_call(url, token, "get_snapshot", {})
    assert not err, snap
    assert snap["non_disponibili"] == []

    async def one(tool, args):
        e, out = await mcp_call(url, token, tool, args)
        assert not e, out
        return out

    assert snap["portafogli"] == await one("list_portfolios", {})
    assert snap["posizioni"] == {pid: await one("get_positions", {"portfolio_id": pid})}
    limits = await one("get_risk_limits", {"portfolio_id": pid})
    assert snap["limiti"][pid]["kill_switch"] is True == limits["kill_switch"]
    assert snap["limiti"][pid]["profile"] == limits["profile"]
    assert snap["blocchi"] == await one("get_trading_halt", {})
    orders = await one("list_orders", {"status": "open"})
    assert [o["id"] for o in snap["ordini_aperti"]] == [o["id"] for o in orders]
    assert [o["symbol"] for o in orders] == ["AAPL"]  # the other portfolio's order is not the agent's
    assert snap["allarmi"] == await one("get_triggered_alerts", {"limit": 20})
    assert snap["attivita"]["items"] == (await one("get_activity_feed", {"limit": 30}))["items"]
    assert snap["decisioni"] == await one("get_decisions", {"limit": 20})
    assert snap["regole_del_team"] == await one("get_decisions", {"kind": "team_rule", "limit": 200})
    assert [m["market"] for m in snap["mercati"]] == [m["market"] for m in await one("get_market_status", {})]
    assert snap["giro"] is None

    # one portfolio: the agent's only; a foreign one is refused as by the single tools
    err, only = await mcp_call(url, token, "get_snapshot", {"portfolio_id": pid})
    assert not err and list(only["posizioni"]) == [pid]
    err, refused = await mcp_call(url, token, "get_snapshot", {"portfolio_id": str(other.id)})
    assert err and refused["code"] == "FORBIDDEN"
    # a role without the tool
    err, role = await mcp_call(url, notifier, "get_snapshot", {})
    assert err and role["code"] == "FORBIDDEN"


async def test_a_failing_or_slow_section_fails_alone(mcp_server, mcp_call, monkeypatch):
    import asyncio

    from smtrading.mcp import tools_halt, tools_snapshot

    async def broken(ctx, portfolio_id):
        raise RuntimeError("boom")

    async def slow(*a, **k):
        await asyncio.sleep(30)

    monkeypatch.setattr(tools_halt, "_get_trading_halt", broken)
    monkeypatch.setattr(tools_snapshot, "_market_status_section", slow)
    monkeypatch.setattr(tools_snapshot, "SECTION_CAP_S", 1.0)
    err, snap = await mcp_call(mcp_server.url, mcp_server.token, "get_snapshot", {})
    assert not err, snap
    assert snap["blocchi"] is None and snap["mercati"] is None
    assert sorted(x["sezione"] for x in snap["non_disponibili"]) == ["blocchi", "mercati"]
    assert snap["portafogli"] and str(mcp_server.demo_id) in snap["posizioni"]


async def test_the_last_controlled_run_says_why(mcp_server, mcp_call):
    engine = make_engine(mcp_server.db_url)
    now = datetime.now(UTC)
    async with AsyncSession(engine, expire_on_commit=False) as s:
        s.add(Giro(routine_id="r", routine="Sentinella portafogli (oraria)", agente="test-agent",
                   agent_id=mcp_server.agent_id, fire_at=now - timedelta(minutes=3), esito="partito",
                   perche="controllo", motivi=[{"codice": "ingresso", "testo": "segnale d'ingresso: DEM AAPL"}],
                   controlli={}))
        s.add(Giro(routine_id="r", routine="Sentinella portafogli (oraria)", agente="test-agent",
                   agent_id=mcp_server.agent_id, fire_at=now - timedelta(hours=1), esito="saltato",
                   perche="niente", motivi=[], controlli={}))
        await s.commit()
    await engine.dispose()
    err, snap = await mcp_call(mcp_server.url, mcp_server.token, "get_snapshot", {})
    assert not err, snap
    assert snap["giro"]["routine"] == "Sentinella portafogli (oraria)"
    assert snap["giro"]["perche"] == "controllo"
    assert snap["giro"]["motivi"] == ["segnale d'ingresso: DEM AAPL"]


async def test_review_another_agents_run_is_not_shown(mcp_server, mcp_call):
    """`giro` is the calling agent's own last run: another agent's newer run never shows."""
    engine = make_engine(mcp_server.db_url)
    now = datetime.now(UTC)
    async with AsyncSession(engine, expire_on_commit=False) as s:
        other, _ = await agents.create_agent(s, "Risk Manager")
        s.add(Giro(routine_id="r2", routine="Sentinella rischio (oraria)", agente="Risk Manager",
                   agent_id=other.id, fire_at=now - timedelta(minutes=1), esito="partito",
                   perche="controllo", motivi=[{"codice": "x", "testo": "segreto dell'altro"}], controlli={}))
        await s.commit()
    await engine.dispose()
    err, snap = await mcp_call(mcp_server.url, mcp_server.token, "get_snapshot", {})
    assert not err, snap
    assert snap["giro"] is None or "segreto dell'altro" not in snap["giro"]["motivi"]
