"""«Ultimi eseguiti» (dashboard, Matteo 10/12): `GET /api/dashboard/recent-executions`,
read by a viewer. Only filled orders and the rejects of the last 7 days, only the
dashboard's portfolios (the real-money ones), newest first, at most `limit`; each sell
with its realized result on the average cost (gain, loss, partial sell, unknown basis)."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from general_view import link_real_money
from sqlalchemy import delete, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.common.config import get_settings
from smtrading.common.db import make_engine
from smtrading.engine.models import Fill, Order, OrderSide, OrderStatus, OrderType
from smtrading.engine.quotesource import FakeMarketData
from smtrading.engine.service import PlaceOrderRequest, close_position, place_order
from smtrading.events import discard_post_commit
from smtrading.portfolios.models import Portfolio, PortfolioStatus
from smtrading.portfolios.service import create_portfolio
from smtrading.seed import run_seed

D = Decimal
OPEN = datetime(2026, 11, 10, 15, 0, tzinfo=UTC)  # Tuesday: NASDAQ open
PASSWORD = "correct-horse-battery"


@pytest.fixture
async def env(fresh_db, redis_url, monkeypatch):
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
    qs = FakeMarketData()
    qs.set_fx("EUR", "USD", D("1.25"))

    class NS:
        pass

    ns = NS()
    ns.sm, ns.qs = sm, qs
    yield ns
    await engine.dispose()


async def _commit(s):
    discard_post_commit(s)
    await s.commit()


async def _buy(env, pid, symbol, qty):
    async with env.sm() as s:
        o = await place_order(s, env.qs, PlaceOrderRequest(
            portfolio_id=pid, symbol=symbol, side=OrderSide.buy, type=OrderType.market,
            qty=D(qty), source="admin"), now=OPEN)
        await _commit(s)
    return o.id


async def _sell(env, pid, symbol, qty):
    async with env.sm() as s:
        o = await close_position(s, env.qs, pid, symbol, D(qty), source="admin", now=OPEN)
        await _commit(s)
    return o.id


async def _at(env, order_id, ts):
    """The order's fills (and update) at `ts`: the rows' times, under test control."""
    async with env.sm() as s:
        await s.execute(update(Fill).where(Fill.order_id == order_id).values(created_at=ts))
        await s.execute(update(Order).where(Order.id == order_id).values(updated_at=ts))
        await s.commit()


@pytest.fixture
async def book(env):
    now = datetime.now(UTC)
    ids: dict = {"now": now}
    async with env.sm() as s:
        real = await create_portfolio(s, name="Conto reale", initial_cash=D(20000))
        sim = await create_portfolio(s, name="Laboratorio", initial_cash=D(20000))
        await _commit(s)
    ids["real"], ids["sim"] = real.id, sim.id
    q = env.qs.set_quote
    q("AAPL", D("199"), D("200"), None)
    ids["buy"] = await _buy(env, real.id, "AAPL", 10)  # 10 @ 200
    q("AAPL", D("219"), D("220"), None)
    ids["gain"] = await _sell(env, real.id, "AAPL", 4)  # 4 @ 219: +76 USD, +9.5 %
    q("AAPL", D("179"), D("180"), None)
    ids["loss"] = await _sell(env, real.id, "AAPL", 6)  # 6 @ 179: −126 USD, −10.5 %
    q("NVDA", D("99"), D("100"), None)
    nvda_buy = await _buy(env, real.id, "NVDA", 3)
    ids["unknown"] = await _sell(env, real.id, "NVDA", 3)
    q("MSFT", D("399"), D("400"), None)
    ids["msft"] = await _buy(env, real.id, "MSFT", 1)
    ids["sim_buy"] = await _buy(env, sim.id, "MSFT", 1)  # not a dashboard portfolio
    times = [("buy", 9), ("gain", 8), ("loss", 7), ("unknown", 5), ("msft", 3), ("sim_buy", 1)]
    for key, hours in times:
        await _at(env, ids[key], now - timedelta(hours=hours))
    async with env.sm() as s:
        # the NVDA shares were bought before the link: no fill explains them
        await s.execute(delete(Fill).where(Fill.order_id == nvda_buy))

        def order(pid, status, hours, **kw):
            o = Order(portfolio_id=pid, symbol="AAPL", side=OrderSide.buy,
                      type=OrderType.limit, qty=D(1), limit_price=D(150), status=status,
                      source="admin", updated_at=now - timedelta(hours=hours),
                      created_at=now - timedelta(hours=hours), **kw)
            s.add(o)
            return o

        rej = order(real.id, OrderStatus.rejected, 6, reject_code="INSUFFICIENT_CASH",
                    reject_message="liquidità insufficiente")
        order(real.id, OrderStatus.rejected, 24 * 8, reject_code="X")  # too old
        order(real.id, OrderStatus.canceled, 2)
        order(real.id, OrderStatus.expired, 2)
        order(real.id, OrderStatus.new, 2)
        order(sim.id, OrderStatus.rejected, 2, reject_code="X")
        await s.flush()
        ids["rejected"] = rej.id
        await link_real_money(s, real.id)
        await s.commit()
    return ids


@pytest.fixture
async def client(env, redis_url):
    from smtrading.admin.auth import hash_password
    from smtrading.admin.models import AdminUser
    from smtrading.api.main import create_app
    from smtrading.mcp.runtime import McpRuntime

    async with env.sm() as s:
        email = f"viewer-{uuid.uuid4().hex[:8]}@example.com"
        s.add(AdminUser(email=email, password_hash=await hash_password(PASSWORD),
                        role="viewer"))
        await s.commit()
    qs = env.qs
    app = create_app(runtime_factory=lambda sm_, redis_: McpRuntime(sm_, redis_, qs, qs))
    started, stop = asyncio.Event(), asyncio.Event()

    async def run_lifespan():
        async with app.router.lifespan_context(app):
            started.set()
            await stop.wait()

    lifespan = asyncio.create_task(run_lifespan())
    await asyncio.wait_for(started.wait(), 15)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            r = await c.post("/api/auth/login", json={"email": email, "password": PASSWORD})
            assert r.status_code == 200, r.text
            yield c
    finally:
        stop.set()
        await lifespan


async def test_fills_and_recent_rejects_of_the_dashboard_portfolios(env, book, client):
    r = await client.get("/api/dashboard/recent-executions")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["portfolio_ids"] == [str(book["real"])]
    items = body["items"]
    # newest first; no canceled/expired/open order, no old reject, no simulated portfolio
    assert [i["order_id"] for i in items] == [
        str(book[k]) for k in ("msft", "unknown", "rejected", "loss", "gain", "buy")]
    assert {i["portfolio_name"] for i in items} == {"Conto reale"}
    assert all(i["real"] for i in items)
    ts = [datetime.fromisoformat(i["ts"]) for i in items]
    assert ts == sorted(ts, reverse=True)

    by = {i["order_id"]: i for i in items}
    buy = by[str(book["buy"])]
    assert buy["kind"] == "filled" and buy["side"] == "buy" and buy["symbol"] == "AAPL"
    assert D(buy["qty"]) == 10 and D(buy["price"]) == 200 and D(buy["value"]) == 2000
    assert buy["currency"] == "USD" and buy["closes"] is False
    assert buy["realized_pnl"] is None and buy["trade_key"] == str(book["buy"])

    gain = by[str(book["gain"])]
    assert gain["closes"] is True and gain["side"] == "sell"
    assert D(gain["realized_pnl"]) == D("76.00")  # (219 − 200) × 4, gross
    assert D(gain["realized_pnl_eur"]) == D("60.80")  # at 1.25 USD per EUR
    assert D(gain["realized_pnl_pct"]) == D("9.50")
    assert gain["trade_key"] == str(book["buy"])  # the trade it closed

    loss = by[str(book["loss"])]  # the rest of the position, same average cost
    assert D(loss["realized_pnl"]) == D("-126.00") and D(loss["realized_pnl_pct"]) == D("-10.50")

    unknown = by[str(book["unknown"])]
    assert unknown["closes"] is True and unknown["realized_pnl"] is None
    assert unknown["realized_pnl_eur"] is None and unknown["realized_pnl_pct"] is None

    rej = by[str(book["rejected"])]
    assert rej["kind"] == "rejected" and rej["reject_message"] == "liquidità insufficiente"
    assert rej["reject_code"] == "INSUFFICIENT_CASH" and rej["trade_key"] is None
    assert rej["realized_pnl"] is None and D(rej["qty"]) == 1


async def test_limit(env, book, client):
    r = await client.get("/api/dashboard/recent-executions", params={"limit": 2})
    assert [i["order_id"] for i in r.json()["items"]] == [str(book["msft"]),
                                                         str(book["unknown"])]
    assert (await client.get("/api/dashboard/recent-executions",
                             params={"limit": 16})).status_code >= 400
    assert (await client.get("/api/dashboard/recent-executions",
                             params={"limit": 0})).status_code >= 400


async def test_at_most_fifteen_rows(env, client):
    async with env.sm() as s:
        p = await create_portfolio(s, name="Conto reale", initial_cash=D(20000))
        await link_real_money(s, p.id)
        for n in range(20):
            s.add(Order(portfolio_id=p.id, symbol="AAPL", side=OrderSide.buy,
                        type=OrderType.market, qty=D(1), status=OrderStatus.rejected,
                        reject_code="X", source="admin",
                        updated_at=datetime.now(UTC) - timedelta(minutes=n)))
        await s.commit()
    items = (await client.get("/api/dashboard/recent-executions")).json()["items"]
    assert len(items) == 15


async def test_nothing_yet(env, client):
    body = (await client.get("/api/dashboard/recent-executions")).json()
    assert body == {"portfolio_ids": [], "items": []}
