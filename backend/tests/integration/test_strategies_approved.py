"""«Strategie», «Approvate»: every approved strategy of every portfolio, also the ones
that never traded, from the CEO's decisions (the same rules as «Segnali») and the latest
allocation of the portfolio; a viewer reads `GET /api/strategies/approved`."""

import asyncio
import uuid
from datetime import datetime

import httpx
import pytest
from redis.asyncio import Redis
from sqlalchemy import update
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.activity.models import Decision
from smtrading.agents import service as agents
from smtrading.common.config import get_settings
from smtrading.common.db import make_engine
from smtrading.portfolios.models import Portfolio, PortfolioStatus
from smtrading.seed import run_seed
from smtrading.strategies.approved import approved_by_portfolio, share_text

PASSWORD = "correct-horse-battery"


class Env:
    def __init__(self, session):
        self.s = session

    async def setup(self):
        self.ceo, _ = await agents.create_agent(self.s, "CEO SMT-approved")
        self.pm, _ = await agents.create_agent(self.s, "PM SMT-approved")
        self.mod = Portfolio(name="Moderato AP", code="ZMOD")
        self.rea = Portfolio(name="Reale AP", code="ZREA")
        self.old = Portfolio(name="Archivio AP", status=PortfolioStatus.archived)
        self.s.add_all([self.mod, self.rea, self.old])
        await self.s.flush()

    async def decision(self, kind="strategy", portfolio=None, symbols=(), agent=None,
                       summary="s", outcome=None, reason=None, subject=None,
                       **details) -> Decision:
        d = Decision(agent_id=(agent or self.ceo).id, kind=kind, summary=summary,
                     details=details, symbols=list(symbols), outcome=outcome, reason=reason,
                     subject=subject, portfolio_id=portfolio.id if portfolio else None)
        self.s.add(d)
        await self.s.flush()
        return d

    async def groups(self):
        mine = {self.mod.id, self.rea.id, self.old.id, None}
        return {g.portfolio_code: g for g in await approved_by_portfolio(self.s)
                if g.portfolio_id in mine}


@pytest.fixture
async def env(db_session):
    e = Env(db_session)
    await e.setup()
    return e


async def test_approved_without_trades_with_limits_and_allocation(env):
    first = await env.decision(
        portfolio=env.mod, symbols=["ZZA", "ZZB"], ref="STR-901", status="approvata",
        strategy="rsi_reversion", timeframe="1d", subject="RSI su ZZ",
        params={"period": 4, "buy_below": 20, "sell_above": 65, "slippage_bps": 5},
        limits={"stop_pct": 5, "max_positions": 1}, summary="STR-901 approvata con limiti")
    mod = await env.decision(
        portfolio=env.mod, ref="STR-901", outcome="modificata", summary="STR-901 stop 4%",
        reason="stop più stretto", limits={"stop_pct": 4})
    await env.decision(portfolio=env.mod, ref="STR-902", status="approvata",
                       strategy="sma_cross", params={"fast": 10, "slow": 50},
                       timeframe="1d", symbols=["ZZC"])
    await env.decision(portfolio=env.mod, ref="STR-902", status="revocata")  # gone
    await env.decision(portfolio=env.mod, ref="STR-903", status="respinta",
                       strategy="momentum", symbols=["ZZD"])  # never approved
    await env.decision(portfolio=env.old, ref="STR-904", status="approvata",
                       strategy="momentum", symbols=["ZZE"])  # archived portfolio
    await env.decision(portfolio=env.rea, ref="STR-905", status="approvata",
                       strategy="donchian", params={"entry": 20, "exit": 15},
                       timeframe="1d", symbols=["ZZF"])
    # allocations: the latest approved one counts; a PM proposal does not
    await env.decision(kind="allocation", portfolio=env.mod, outcome="approvata",
                       ref="ALLOC-OLD", weights={"STR-901": 10})
    alloc = await env.decision(
        kind="allocation", portfolio=env.mod, outcome="modificata", ref="ALLOC-MOD-2",
        subject="Allocazione MOD", summary="STR-901 un posto da 20%",
        weights={"STR-901": {"weight_pct_each": 20, "max_positions": 1}, "cash_min": 20})
    await env.decision(kind="allocation", portfolio=env.mod, agent=env.pm,
                       outcome="informativa", status="proposta", ref="ALLOC-PROP",
                       weights={"STR-901": 90})
    await env.decision(kind="allocation", portfolio=env.rea, outcome="approvata",
                       ref="ALLOC-REA", weights_pct={"STR-777": 100})

    groups = await env.groups()
    assert set(groups) == {"ZMOD", "ZREA"}
    g = groups["ZMOD"]
    assert g.portfolio_name == "Moderato AP"
    assert g.allocation.ref == "ALLOC-MOD-2" and g.allocation.decision_id == alloc.id
    assert g.allocation.approver == "CEO SMT-approved"
    [s] = g.strategies
    assert s.ref == "STR-901" and s.name == "RSI su ZZ" and s.status == "modificata"
    assert s.type == "rsi_reversion" and s.timeframe == "1d"
    assert s.params == {"period": 4, "buy_below": 20, "sell_above": 65}  # no execution keys
    assert s.symbols == ["ZZA", "ZZB"]
    assert s.limits == {"stop_pct": 4}  # the modificata's limits replace the approval's
    assert s.summary == "STR-901 stop 4%" and s.reason == "stop più stretto"
    assert s.approved_at == first.created_at and s.updated_at == mod.created_at
    assert s.decision_id == mod.id and s.approver == "CEO SMT-approved"
    assert s.allocation == "20% a posizione, max 1 posizione"
    [r] = groups["ZREA"].strategies
    assert r.ref == "STR-905" and r.allocation is None  # not named by the allocation
    assert r.params == {"entry": 20, "exit": 15} and r.limits is None


async def test_strategy_without_portfolio_is_listed_last(env):
    await env.decision(ref="STR-906", status="approvata", strategy="momentum",
                       symbols=["ZZG"])
    await env.decision(portfolio=env.rea, ref="STR-907", status="approvata",
                       strategy="momentum", symbols=["ZZH"])
    out = [g for g in await approved_by_portfolio(env.s)
           if g.portfolio_id in (env.rea.id, None)]
    assert [g.portfolio_code for g in out] == ["ZREA", None]
    assert out[-1].allocation is None
    assert "STR-906" in [s.ref for s in out[-1].strategies]


def test_share_text():
    assert share_text(35) == "35%"
    assert share_text("20") == "20%"
    assert share_text(12.5) == "12.5%"
    assert share_text("100% dei posti ammessi") == "100% dei posti ammessi"
    assert share_text({"max_positions": 0,
                       "note": "nessun nuovo ingresso; posizioni aperte gestite"}) == (
        "nessun nuovo ingresso; posizioni aperte gestite")
    assert share_text({"weight_pct": 30, "max_positions": 2}) == "30%, max 2 posizioni"
    assert share_text({"tif": "gtc"}) == "tif: gtc"
    assert share_text(None) is None and share_text({}) is None


@pytest.fixture
async def app_env(fresh_db, redis_url, monkeypatch):
    monkeypatch.setenv("SMT_DATABASE_URL", fresh_db)
    monkeypatch.setenv("SMT_REDIS_URL", redis_url)
    monkeypatch.setenv("SMT_MASTER_KEY", "test-master-key")
    monkeypatch.setenv("SMT_ADMIN_EMAIL", "admin@example.com")
    monkeypatch.setenv("SMT_ADMIN_PASSWORD", "test-password")
    get_settings.cache_clear()
    engine = make_engine(fresh_db)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    async with sm() as s:
        await run_seed(s)
        await s.execute(update(Portfolio).values(status=PortfolioStatus.archived))  # Demo
        await s.commit()
    yield sm
    await engine.dispose()


async def test_api_viewer_reads(app_env, redis_url):
    from smtrading.admin.auth import hash_password
    from smtrading.admin.models import AdminUser
    from smtrading.admin.routes_strategies import APPROVED_KEY, CACHE_TTL_S
    from smtrading.api.main import create_app
    from smtrading.engine.quotesource import FakeMarketData
    from smtrading.mcp.runtime import McpRuntime

    sm = app_env
    email = f"viewer-{uuid.uuid4().hex[:8]}@example.com"
    async with sm() as s:
        ceo, _ = await agents.create_agent(s, "CEO")
        p = Portfolio(name="Portafoglio Reale", code="ZRE")
        s.add(p)
        await s.flush()
        s.add(Decision(agent_id=ceo.id, kind="strategy", portfolio_id=p.id,
                       summary="STR-401 approvata", symbols=["VTI"],
                       details={"ref": "STR-401", "status": "approvata",
                                "strategy": "donchian", "params": {"entry": 20},
                                "timeframe": "1d", "limits": {"stop_loss_pct": 5}}))
        s.add(Decision(agent_id=ceo.id, kind="allocation", portfolio_id=p.id,
                       summary="REA 100% STR-401", outcome="approvata",
                       details={"ref": "ALLOC-REA", "weights": {"STR-401": 100}}))
        s.add(AdminUser(email=email, password_hash=await hash_password(PASSWORD),
                        role="viewer"))
        await s.commit()
    qs = FakeMarketData()
    app = create_app(runtime_factory=lambda sm_, redis_: McpRuntime(sm_, redis_, qs, qs))
    started, stop = asyncio.Event(), asyncio.Event()

    async def run_lifespan():
        async with app.router.lifespan_context(app):
            started.set()
            await stop.wait()

    lifespan = asyncio.create_task(run_lifespan())
    await asyncio.wait_for(started.wait(), 15)
    redis = Redis.from_url(redis_url)
    await redis.delete(APPROVED_KEY)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            r = await c.post("/api/auth/login", json={"email": email, "password": PASSWORD})
            assert r.status_code == 200, r.text
            r = await c.get("/api/strategies/approved")
            assert r.status_code == 200, r.text
            body = r.json()
            assert 0 < await redis.ttl(APPROVED_KEY) <= CACHE_TTL_S
            again = await c.get("/api/strategies/approved")
            assert again.json() == body
        await redis.delete(APPROVED_KEY)
    finally:
        stop.set()
        await lifespan
        await redis.aclose()
    assert datetime.fromisoformat(body["as_of"])
    [g] = body["portfolios"]
    assert g["portfolio_code"] == "ZRE" and g["allocation"]["ref"] == "ALLOC-REA"
    [s] = g["strategies"]
    assert s["ref"] == "STR-401" and s["status"] == "approvata"
    assert s["type"] == "donchian" and s["symbols"] == ["VTI"]
    assert s["limits"] == {"stop_loss_pct": 5} and s["allocation"] == "100%"
    assert s["approver"] == "CEO" and s["approved_at"]
