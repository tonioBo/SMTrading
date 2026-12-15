"""Admin API: portfolios, ledger movements (JSON + CSV), cash moves, reversal, reset, orders."""

import asyncio
import csv
import io
import json
import uuid
from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest
import redis.asyncio as aioredis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.common.config import get_settings
from smtrading.common.db import make_engine

D = Decimal
PASSWORD = "correct-horse-battery"


@pytest.fixture
async def admin(fresh_db, redis_url, monkeypatch):
    """A logged-in client (CSRF header set) on a seeded fresh database.

    Yields a namespace with `client`, `sm` (sessionmaker), `qs` (the FakeMarketData of
    the app runtime) and `redis_url`."""
    from smtrading.admin.auth import hash_password
    from smtrading.admin.models import AdminUser
    from smtrading.api.main import create_app
    from smtrading.engine.quotesource import FakeMarketData
    from smtrading.mcp.runtime import McpRuntime
    from smtrading.seed import run_seed

    monkeypatch.setenv("SMT_DATABASE_URL", fresh_db)
    monkeypatch.setenv("SMT_REDIS_URL", redis_url)
    monkeypatch.setenv("SMT_MASTER_KEY", "test-master-key")
    monkeypatch.setenv("SMT_ADMIN_EMAIL", "admin@example.com")
    monkeypatch.setenv("SMT_ADMIN_PASSWORD", "test-password")
    get_settings.cache_clear()

    engine = make_engine(fresh_db)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    email = f"admin-{uuid.uuid4().hex[:8]}@example.com"
    async with sm() as s:
        await run_seed(s)
        s.add(AdminUser(email=email, password_hash=await hash_password(PASSWORD)))
        await s.commit()

    qs = FakeMarketData()
    qs.set_fx("EUR", "USD", D("1.25"))
    qs.set_quote("AAPL", D("200.00"), D("200.10"), D("200.05"))
    qs.set_quote("BTC-USD", D("50000.00"), D("50010.00"), D("50005.00"))
    app = create_app(runtime_factory=lambda sm_, redis: McpRuntime(sm_, redis, qs, qs))
    started, stop = asyncio.Event(), asyncio.Event()

    async def run_lifespan():
        async with app.router.lifespan_context(app):
            started.set()
            await stop.wait()

    lifespan = asyncio.create_task(run_lifespan())
    await asyncio.wait_for(started.wait(), 15)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r = await client.post("/api/auth/login", json={"email": email, "password": PASSWORD})
            assert r.status_code == 200
            client.headers["X-CSRF-Token"] = client.cookies["smt_csrf"]

            class NS:
                pass

            ns = NS()
            ns.client, ns.sm, ns.qs, ns.redis_url = client, sm, qs, redis_url
            yield ns
    finally:
        stop.set()
        await lifespan
        await engine.dispose()


async def _create(client, name=None, **extra) -> dict:
    body = {"name": name or f"P-{uuid.uuid4().hex[:8]}", "initial_cash": "10000", **extra}
    r = await client.post("/api/portfolios", json=body)
    assert r.status_code == 200, r.text
    return r.json()


async def _journal_count(sm, type_=None) -> int:
    from smtrading.ledger.models import Journal

    async with sm() as s:
        q = select(func.count()).select_from(Journal)
        if type_ is not None:
            q = q.where(Journal.type == type_)
        return await s.scalar(q)


async def test_portfolio_crud(admin):
    c = admin.client
    created = await _create(c, leverage="2", slippage_bps=5, timezone="Europe/Rome")
    pid = created["id"]
    assert created["leverage"] == "2" and created["slippage_bps"] == 5
    assert created["status"] == "active" and created["base_currency"] == "EUR"
    assert created["equity_eur"] == "10000"

    listed = (await c.get("/api/portfolios", params={"all": 1})).json()
    mine = next(p for p in listed if p["id"] == pid)
    assert mine["equity_eur"] == "10000"
    assert "day_pnl_eur" in mine and "Demo" in {p["name"] for p in listed}

    got = (await c.get(f"/api/portfolios/{pid}")).json()
    assert got["name"] == created["name"]

    r = await c.patch(f"/api/portfolios/{pid}", json={
        "name": "Renamed " + pid[:8], "leverage": "3", "maintenance_margin_pct": "40",
        "warning_margin_pct": "70", "slippage_bps": 10, "timezone": "UTC",
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["name"], body["leverage"], body["maintenance_margin_pct"]) == (
        "Renamed " + pid[:8], "3", "40",
    )
    assert (body["warning_margin_pct"], body["slippage_bps"], body["timezone"]) == (
        "70", 10, "UTC",
    )

    locked = await c.patch(f"/api/portfolios/{pid}", json={"status": "locked"})
    assert locked.json()["status"] == "locked"

    from smtrading.portfolios.models import Portfolio, PortfolioStatus

    async with admin.sm() as s:
        p = await s.get(Portfolio, uuid.UUID(pid))
        p.status = PortfolioStatus.reduce_only
        p.reduce_only_reason = "daily_loss"
        p.reduce_only_until = datetime.now(UTC)
        await s.commit()
    active = (await c.patch(f"/api/portfolios/{pid}", json={"status": "active"})).json()
    assert active["status"] == "active"
    assert active["reduce_only_reason"] is None and active["reduce_only_until"] is None

    bad_status = await c.patch(f"/api/portfolios/{pid}", json={"status": "reduce_only"})
    assert bad_status.status_code == 400

    missing = await c.get(f"/api/portfolios/{uuid.uuid4()}")
    assert missing.status_code == 404 and missing.json()["code"] == "NOT_FOUND"


async def test_duplicate_name(admin):
    created = await _create(admin.client)
    r = await admin.client.post(
        "/api/portfolios", json={"name": created["name"], "initial_cash": "1"}
    )
    assert r.status_code == 400
    assert r.json()["code"] == "INVALID_ORDER" and r.json()["details"]["field"] == "name"


async def test_portfolio_code(admin):
    """`code` (the agents' short code): optional, uppercased, 2-6 letters/digits, unique
    among the portfolios that are not archived; empty clears it; shown in the list. An
    archived portfolio's code can be reused; restored, it loses it when taken."""
    c = admin.client
    a = await _create(c, code="xa1")
    assert a["code"] == "XA1"
    assert (await _create(c))["code"] is None
    listed = (await c.get("/api/portfolios", params={"all": 1})).json()
    assert next(p for p in listed if p["id"] == a["id"])["code"] == "XA1"

    for bad in ("X", "TOOLONG7", "A-B", "àè"):
        r = await c.post("/api/portfolios", json={"name": "Bad " + bad, "initial_cash": "1",
                                                   "code": bad})
        assert r.status_code == 400 and r.json()["details"]["field"] == "code", bad
    dup = await c.post("/api/portfolios", json={"name": "Dup", "initial_cash": "1",
                                                "code": "XA1"})
    assert dup.status_code == 400 and dup.json()["details"]["field"] == "code"

    b = await _create(c)
    r = await c.patch(f"/api/portfolios/{b['id']}", json={"code": "XA1"})
    assert r.status_code == 400 and r.json()["details"]["field"] == "code"
    r = await c.patch(f"/api/portfolios/{a['id']}", json={"code": "XA1"})  # its own: ok
    assert r.status_code == 200 and r.json()["code"] == "XA1"
    r = await c.patch(f"/api/portfolios/{a['id']}", json={"code": ""})
    assert r.status_code == 200 and r.json()["code"] is None
    r = await c.patch(f"/api/portfolios/{a['id']}", json={"code": "XA1"})
    assert r.json()["code"] == "XA1"

    assert (await c.post(f"/api/portfolios/{a['id']}/archive")).status_code == 200
    r = await c.patch(f"/api/portfolios/{b['id']}", json={"code": "XA1"})
    assert r.status_code == 200 and r.json()["code"] == "XA1"
    r = await c.post(f"/api/portfolios/{a['id']}/unarchive")
    assert r.status_code == 200 and r.json()["code"] is None


async def test_patch_leverage_above_10(admin):
    pid = (await _create(admin.client))["id"]
    r = await admin.client.patch(f"/api/portfolios/{pid}", json={"leverage": "11"})
    assert r.status_code == 400
    assert r.json()["code"] == "INVALID_ORDER" and r.json()["details"]["field"] == "leverage"
    ok = await admin.client.patch(f"/api/portfolios/{pid}", json={"leverage": "10"})
    assert ok.status_code == 200


async def test_patch_neurograph_export(admin):
    """`neurograph_export`: the data of a portfolio outside the totals still go to
    Sestante (tagged «prova_intraday»); shown in the portfolio and audited."""
    from smtrading.agents.models import McpAuditLog

    c = admin.client
    pid = (await _create(c))["id"]
    assert (await c.get(f"/api/portfolios/{pid}")).json()["neurograph_export"] is False
    r = await c.patch(f"/api/portfolios/{pid}",
                      json={"in_totals": False, "neurograph_export": True})
    assert r.status_code == 200, r.text
    assert (await c.get(f"/api/portfolios/{pid}")).json()["neurograph_export"] is True
    bad = await c.patch(f"/api/portfolios/{pid}", json={"neurograph_export": None})
    assert bad.status_code == 400 and bad.json()["details"]["field"] == "neurograph_export"
    async with admin.sm() as s:
        rows = list(await s.scalars(select(McpAuditLog).where(
            McpAuditLog.method == "admin:portfolio.neurograph_export")))
    assert [(r.params["portfolio_id"], r.params["neurograph_export"]) for r in rows] == [
        (pid, True)]


async def test_deposit_then_balance(admin):
    c = admin.client
    pid = (await _create(c))["id"]
    r = await c.post(f"/api/portfolios/{pid}/deposit", json={
        "amount": "250.50", "currency": "EUR", "reason": "top-up",
    })
    assert r.status_code == 200, r.text
    assert r.json()["journal"]["type"] == "DEPOSIT"
    val = (await c.get(f"/api/portfolios/{pid}/valuation")).json()
    assert val["cash"] == {"EUR": "10250.5"} and val["equity_eur"] == "10250.5"

    w = await c.post(f"/api/portfolios/{pid}/withdraw", json={"amount": "50.5"})
    assert w.status_code == 200 and w.json()["journal"]["type"] == "WITHDRAWAL"
    too_much = await c.post(f"/api/portfolios/{pid}/withdraw", json={"amount": "99999"})
    assert too_much.status_code == 400 and too_much.json()["code"] == "INSUFFICIENT_FUNDS"
    val = (await c.get(f"/api/portfolios/{pid}/valuation")).json()
    assert val["cash"] == {"EUR": "10200"}


async def test_idempotency_key_single_journal(admin):
    from redis.asyncio import Redis

    c = admin.client
    pid = (await _create(c))["id"]
    before = await _journal_count(admin.sm)
    headers = {"Idempotency-Key": "dep-" + uuid.uuid4().hex}
    first = await c.post(f"/api/portfolios/{pid}/deposit", json={"amount": "10"}, headers=headers)
    second = await c.post(f"/api/portfolios/{pid}/deposit", json={"amount": "10"}, headers=headers)
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert await _journal_count(admin.sm) == before + 1

    # the same key with a different body (or another portfolio) -> 422, nothing posted
    other = await c.post(f"/api/portfolios/{pid}/deposit", json={"amount": "11"}, headers=headers)
    assert other.status_code == 422 and other.json()["code"] == "INVALID_ORDER"
    assert other.json()["message"] == "Idempotency-Key riutilizzata con dati diversi"
    pid2 = (await _create(c))["id"]
    elsewhere = await c.post(
        f"/api/portfolios/{pid2}/deposit", json={"amount": "10"}, headers=headers
    )
    assert elsewhere.status_code == 422
    before = await _journal_count(admin.sm)

    # a request still in flight with the same key -> 409
    redis = Redis.from_url(admin.redis_url)
    key = "dep-" + uuid.uuid4().hex
    try:
        await redis.set(f"idem:deposit:{key}:lock", "1", ex=60)
        busy = await c.post(
            f"/api/portfolios/{pid}/deposit", json={"amount": "10"},
            headers={"Idempotency-Key": key},
        )
        assert busy.status_code == 409
        assert await redis.get(f"idem:deposit:{key}:lock") == b"1"  # not ours: kept
        assert await redis.get(f"idem:deposit:{headers['Idempotency-Key']}:lock") is None
        stored = await redis.get(f"idem:deposit:{headers['Idempotency-Key']}")
        assert json.loads(stored)["status"] == 200
        assert 0 < await redis.ttl(f"idem:deposit:{headers['Idempotency-Key']}") <= 24 * 3600
    finally:
        await redis.aclose()
    assert await _journal_count(admin.sm) == before


async def test_reverse_empty_reason(admin):
    c = admin.client
    pid = (await _create(c))["id"]
    jid = (await c.post(f"/api/portfolios/{pid}/deposit", json={"amount": "10"})).json()[
        "journal"]["id"]
    r = await c.post(f"/api/journals/{jid}/reverse", json={"reason": "   "})
    assert r.status_code == 400 and r.json()["code"] == "INVALID_REVERSAL"
    ok = await c.post(f"/api/journals/{jid}/reverse", json={"reason": "errore"})
    assert ok.status_code == 200, ok.text
    assert ok.json()["type"] == "REVERSAL" and ok.json()["reversed_journal_id"] == jid
    again = await c.post(f"/api/journals/{jid}/reverse", json={"reason": "errore"})
    assert again.status_code == 400 and again.json()["code"] == "ALREADY_REVERSED"


async def test_reverse_deposit_keeps_day_pnl(admin):
    from datetime import UTC, datetime

    from smtrading.corporate.snapshots import ensure_day_open
    from smtrading.portfolios.models import Portfolio

    c = admin.client
    pid = (await _create(c))["id"]
    async with admin.sm() as s:
        await ensure_day_open(s, admin.qs, await s.get(Portfolio, uuid.UUID(pid)), datetime.now(UTC))
        await s.commit()
    assert (await c.get(f"/api/portfolios/{pid}")).json()["day_pnl_eur"] == "0"
    jid = (await c.post(f"/api/portfolios/{pid}/deposit", json={"amount": "500"})).json()[
        "journal"]["id"]
    r = await c.post(f"/api/journals/{jid}/reverse", json={"reason": "importo errato"})
    assert r.status_code == 200, r.text
    detail = (await c.get(f"/api/portfolios/{pid}")).json()
    assert detail["day_pnl_eur"] == "0" and detail["status"] == "active"


async def test_reverse_reset_refused(admin):
    """Ruling R13: a RESET journal is never reversed."""
    from smtrading.ledger.models import Journal, JournalType

    c = admin.client
    pid = (await _create(c))["id"]
    r = await c.post(f"/api/portfolios/{pid}/reset", json={
        "new_cash": "5000", "currency": "EUR", "reason": "ripartenza",
    })
    assert r.status_code == 200, r.text
    async with admin.sm() as s:
        jid = await s.scalar(select(Journal.id).where(Journal.type == JournalType.RESET)
                             .order_by(Journal.created_at.desc()).limit(1))
    before = await _journal_count(admin.sm)
    r = await c.post(f"/api/journals/{jid}/reverse", json={"reason": "ops"})
    assert r.status_code == 400
    assert r.json()["code"] == "INVALID_REVERSAL"
    assert r.json()["message"] == "Il reset non si può stornare"
    assert await _journal_count(admin.sm) == before


async def _fill(sm, qs, pid, symbol, side, qty):
    from smtrading.engine.execution import execute_fill
    from smtrading.engine.models import Order, OrderSide, OrderStatus, OrderType

    async with sm() as s:
        o = Order(
            portfolio_id=pid, symbol=symbol, side=OrderSide(side), type=OrderType.market,
            qty=D(qty), status=OrderStatus.new,
        )
        s.add(o)
        await s.flush()
        quote = (await qs.get_quotes([symbol]))[symbol]
        res = await execute_fill(s, qs, o.id, quote=quote)
        await s.commit()
        return res.journals[0].id


async def _balance(sm, pid, asset, kind) -> Decimal:
    from smtrading.ledger.service import get_balance, get_or_create_account

    async with sm() as s:
        acct = await get_or_create_account(s, portfolio_id=pid, asset=asset, kind=kind)
        return await get_balance(s, acct.id)


async def test_reverse_trade_refused(admin):
    """Ruling R5: an execution (here the cover of a short) is never reversed."""
    from smtrading.ledger.models import AccountKind

    c = admin.client
    pid = uuid.UUID((await _create(c))["id"])
    opening = await _fill(admin.sm, admin.qs, pid, "AAPL", "sell", "5")
    admin.qs.set_quote("AAPL", D("179.90"), D("180.00"), D("179.95"))  # covered at a profit
    cover = await _fill(admin.sm, admin.qs, pid, "AAPL", "buy", "5")
    before = await _journal_count(admin.sm)
    for jid in (opening, cover):
        r = await c.post(f"/api/journals/{jid}/reverse", json={"reason": "fill errato"})
        assert r.status_code == 400
        assert r.json()["code"] == "INVALID_REVERSAL"
        assert r.json()["message"] == (
            "Non si può stornare un'esecuzione: usa un ordine di segno opposto"
        )
    assert await _journal_count(admin.sm) == before
    assert await _balance(admin.sm, pid, "AAPL", AccountKind.position) == D(0)


async def test_transactions_pagination(admin):
    c = admin.client
    pid = (await _create(c, initial_cash="0"))["id"]
    from smtrading.portfolios.service import deposit

    async with admin.sm() as s:
        for i in range(120):
            await deposit(s, uuid.UUID(pid), D(i + 1), "EUR", author_id="test")
        await s.commit()

    pages, before = [], None
    while True:
        params = {"limit": 50} | ({"before_seq": before} if before else {})
        body = (await c.get(f"/api/portfolios/{pid}/transactions", params=params)).json()
        pages.append(body["items"])
        before = body["next_before_seq"]
        if before is None:
            break
    assert [len(p) for p in pages] == [50, 50, 20]
    seqs = [j["seq"] for p in pages for j in p]
    assert seqs == sorted(seqs, reverse=True) and len(set(seqs)) == 120
    assert pages[0][0]["lines"][0]["quantity"] == "120"
    assert pages[2][-1]["lines"][0]["quantity"] == "1"

    only = (await c.get(
        f"/api/portfolios/{pid}/transactions", params={"type": "WITHDRAWAL"}
    )).json()
    assert only == {"items": [], "next_before_seq": None}


async def test_transactions_csv(admin):
    c = admin.client
    pid = (await _create(c, initial_cash="1234.56"))["id"]
    await c.post(f"/api/portfolios/{pid}/deposit", json={"amount": "1", "reason": "=SUM(A1)"})
    r = await c.get(f"/api/portfolios/{pid}/transactions.csv")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"]
    raw = r.content
    assert raw.startswith("\ufeff".encode())
    rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig")), delimiter=";"))
    assert rows[0] == [
        "seq", "data", "tipo", "asset", "conto", "quantità", "prezzo", "valuta",
        "motivazione", "id_ordine", "id_journal",
    ]
    assert len(rows) == 3
    injected = dict(zip(rows[0], rows[1], strict=True))
    assert injected["motivazione"] == "'=SUM(A1)" and injected["quantità"] == "1"
    row = dict(zip(rows[0], rows[2], strict=True))
    assert row["tipo"] == "DEPOSIT" and row["asset"] == "EUR" and row["conto"] == "cash"
    assert row["quantità"] == "1234,56" and row["motivazione"] == "initial deposit"


async def test_reset_with_open_positions(admin):
    from smtrading.engine.models import OrderSide, OrderType
    from smtrading.engine.service import PlaceOrderRequest, place_order
    from smtrading.events import dispatch_post_commit
    from smtrading.risk.models import EquitySnapshot, SnapshotKind

    c = admin.client
    pid = uuid.UUID((await _create(c, initial_cash="100000"))["id"])
    async with admin.sm() as s:
        await place_order(s, admin.qs, PlaceOrderRequest(
            portfolio_id=pid, symbol="BTC-USD", side=OrderSide.buy, type=OrderType.market,
            qty=D("0.5"), source="admin",
        ))
        await place_order(s, admin.qs, PlaceOrderRequest(
            portfolio_id=pid, symbol="BTC-USD", side=OrderSide.buy, type=OrderType.limit,
            qty=D("0.1"), limit_price=D("1000.00"), source="admin",
        ))
        await s.commit()
        await dispatch_post_commit(s, None)
    assert len((await c.get(f"/api/portfolios/{pid}/positions")).json()) == 1
    # a locked portfolio is unlocked only for the closing orders
    assert (await c.patch(f"/api/portfolios/{pid}", json={"status": "locked"})).status_code == 200

    r = await c.post(f"/api/portfolios/{pid}/reset", json={
        "new_cash": "5000", "currency": "EUR", "reason": "nuovo esperimento",
    })
    assert r.status_code == 200, r.text
    val = (await c.get(f"/api/portfolios/{pid}/valuation")).json()
    assert {k: v for k, v in val["cash"].items() if v != "0"} == {"EUR": "5000"}
    assert val["positions"] == [] and val["equity_eur"] == "5000"
    assert all(v == "0" for v in [*val["collateral"].values(), *val["margin_loan"].values()])
    assert (await c.get(f"/api/portfolios/{pid}/positions")).json() == []
    open_orders = (await c.get(f"/api/portfolios/{pid}/orders", params={"status": "open"})).json()
    assert open_orders == []
    async with admin.sm() as s:
        snaps = list(await s.scalars(select(EquitySnapshot).where(
            EquitySnapshot.portfolio_id == pid, EquitySnapshot.kind == SnapshotKind.day_open,
        )))
    assert len(snaps) == 1 and snaps[0].equity_eur == D(5000)
    detail = (await c.get(f"/api/portfolios/{pid}")).json()
    assert detail["day_pnl_eur"] == "0" and detail["status"] == "locked"
    from smtrading.ledger.models import JournalType

    assert await _journal_count(admin.sm, JournalType.RESET) == 1


async def test_reset_with_closed_market(admin, monkeypatch):
    from smtrading.admin import portfolio_ops
    from smtrading.instruments.market_hours import MarketStatus

    c = admin.client
    pid = uuid.UUID((await _create(c, initial_cash="100000"))["id"])
    await _fill(admin.sm, admin.qs, pid, "AAPL", "buy", "1")
    monkeypatch.setattr(
        portfolio_ops, "market_status",
        lambda market, at: MarketStatus(market, False, None, None),
    )
    r = await c.post(f"/api/portfolios/{pid}/reset", json={"new_cash": "1", "reason": "x"})
    assert r.status_code == 400
    assert r.json()["code"] == "INVALID_ORDER"
    assert r.json()["message"] == "posizioni aperte su mercati chiusi"


async def test_orders_list_and_cancel(admin):
    from smtrading.engine.models import OrderSide, OrderType
    from smtrading.engine.service import PlaceOrderRequest, place_order

    c = admin.client
    pid = uuid.UUID((await _create(c))["id"])
    async with admin.sm() as s:
        o = await place_order(s, admin.qs, PlaceOrderRequest(
            portfolio_id=pid, symbol="BTC-USD", side=OrderSide.buy, type=OrderType.limit,
            qty=D("0.01"), limit_price=D("1000.00"), source="admin",
        ))
        await s.commit()
    orders = (await c.get(f"/api/portfolios/{pid}/orders")).json()
    assert [x["id"] for x in orders] == [str(o.id)] and orders[0]["status"] == "pending"
    assert orders[0]["source"] == "admin"  # a manual order: «Origine» keeps the truth
    r = await c.post(f"/api/orders/{o.id}/cancel")
    assert r.status_code == 200 and r.json()["status"] == "canceled"
    assert r.json()["source"] == "admin"
    again = await c.post(f"/api/orders/{o.id}/cancel")
    assert again.status_code == 400
    assert (await c.get(f"/api/portfolios/{pid}/orders", params={"status": "open"})).json() == []
    perf = await c.get(f"/api/portfolios/{pid}/performance", params={"period": "1m"})
    assert perf.status_code == 200 and "series" in perf.json()
    bad = await c.get(f"/api/portfolios/{pid}/performance", params={"period": "2y"})
    assert bad.status_code == 400


async def test_reset_short_and_leveraged(admin, monkeypatch):
    """A short (collateral) and a leveraged long (margin_loan): every money account ends at
    zero but the new cash."""
    from smtrading.admin import portfolio_ops
    from smtrading.engine import service as engine_service
    from smtrading.instruments.market_hours import MarketStatus
    from smtrading.ledger.models import AccountKind

    def always_open(market, at):
        return MarketStatus(market, True, None, None)

    monkeypatch.setattr(portfolio_ops, "market_status", always_open)
    monkeypatch.setattr(engine_service, "market_status", always_open)
    c = admin.client
    pid = uuid.UUID((await _create(c, initial_cash="100000", leverage="2"))["id"])
    await _fill(admin.sm, admin.qs, pid, "AAPL", "sell", "5")
    await _fill(admin.sm, admin.qs, pid, "BTC-USD", "buy", "2.5")
    val = (await c.get(f"/api/portfolios/{pid}/valuation")).json()
    assert any(v != "0" for v in val["collateral"].values())
    assert any(v != "0" for v in val["margin_loan"].values())

    r = await c.post(f"/api/portfolios/{pid}/reset", json={"new_cash": "777", "reason": "r"})
    assert r.status_code == 200, r.text
    assert len(r.json()["closing_orders"]) == 2
    val = (await c.get(f"/api/portfolios/{pid}/valuation")).json()
    assert val["positions"] == [] and val["equity_eur"] == "777"
    assert {k: v for k, v in val["cash"].items() if v != "0"} == {"EUR": "777"}
    for kind in ("collateral", "margin_loan"):
        assert all(v == "0" for v in val[kind].values()), val
    for asset in ("AAPL", "BTC-USD"):
        assert await _balance(admin.sm, pid, asset, AccountKind.position) == D(0)


async def test_reset_unknown_instrument(admin):
    from smtrading.ledger.models import AccountKind, JournalType
    from smtrading.ledger.service import LineSpec, get_or_create_account, post_journal

    c = admin.client
    pid = uuid.UUID((await _create(c))["id"])
    async with admin.sm() as s:
        pos = await get_or_create_account(s, portfolio_id=pid, asset="ZZZ", kind=AccountKind.position)
        eq = await get_or_create_account(
            s, portfolio_id=None, asset="ZZZ", kind=AccountKind.system_equity
        )
        await post_journal(
            s, type=JournalType.CORPORATE_ACTION, author_type="system", author_id=None,
            lines=[LineSpec(pos.id, D(1)), LineSpec(eq.id, D(-1))],
        )
        await s.commit()
    before = await _journal_count(admin.sm)
    r = await c.post(f"/api/portfolios/{pid}/reset", json={"new_cash": "1", "reason": "x"})
    assert r.status_code == 400 and r.json()["code"] == "INVALID_ORDER"
    assert r.json()["details"] == {"symbols": ["ZZZ"]}
    assert await _journal_count(admin.sm) == before


# --- archive (Task 13) ---------------------------------------------------------------


async def test_archive_hides_freezes_and_restores(admin):
    from smtrading.agents.models import McpAuditLog

    c = admin.client
    p = await _create(c)
    pid = p["id"]
    r = await c.post(f"/api/portfolios/{pid}/archive")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "archived" and body["archived_by"].startswith("admin-")
    assert body["archived_at"] is not None and body["equity_eur"] == "10000"
    assert (await c.post(f"/api/portfolios/{pid}/archive")).status_code == 200  # idempotent

    assert pid not in {x["id"] for x in (await c.get("/api/portfolios", params={"all": 1})).json()}
    listed = (await c.get("/api/portfolios", params={"include_archived": 1})).json()
    assert next(x for x in listed if x["id"] == pid)["status"] == "archived"
    assert (await c.get(f"/api/portfolios/{pid}")).json()["status"] == "archived"
    assert (await c.get(f"/api/portfolios/{pid}/transactions")).status_code == 200
    assert (await c.get(f"/api/portfolios/{pid}/transactions.csv")).status_code == 200

    journals = await _journal_count(admin.sm)
    items = (await c.get(f"/api/portfolios/{pid}/transactions")).json()["items"]
    deposit_id = next(j["id"] for j in items if j["type"] == "DEPOSIT")
    refused = [
        await c.post(f"/api/journals/{deposit_id}/reverse", json={"reason": "x"}),
        await c.patch(f"/api/portfolios/{pid}", json={"leverage": "2"}),
        await c.post(f"/api/portfolios/{pid}/deposit", json={"amount": "10"}),
        await c.post(f"/api/portfolios/{pid}/withdraw", json={"amount": "10"}),
        await c.post(f"/api/portfolios/{pid}/reset", json={"new_cash": "1", "reason": "x"}),
    ]
    for r in refused:
        assert r.status_code == 400, r.text
        assert r.json()["code"] == "PORTFOLIO_ARCHIVED"
        assert r.json()["message"] == "Portafoglio archiviato"
    assert await _journal_count(admin.sm) == journals

    r = await c.post(f"/api/portfolios/{pid}/unarchive")
    assert r.status_code == 200 and r.json()["status"] == "active"
    assert r.json()["archived_at"] is None
    assert pid in {x["id"] for x in (await c.get("/api/portfolios", params={"all": 1})).json()}
    async with admin.sm() as s:
        methods = list(await s.scalars(
            select(McpAuditLog.method).where(McpAuditLog.method.like("admin:portfolio.%"))
            .order_by(McpAuditLog.id)
        ))
    assert methods == ["admin:portfolio.archive", "admin:portfolio.unarchive"]


async def test_archive_refused_with_open_orders_via_api(admin):
    from smtrading.engine.models import Order, OrderSide, OrderStatus, OrderType

    c = admin.client
    pid = (await _create(c))["id"]
    async with admin.sm() as s:
        s.add(Order(
            portfolio_id=uuid.UUID(pid), symbol="AAPL", side=OrderSide.buy,
            type=OrderType.limit, qty=D(1), limit_price=D(100), status=OrderStatus.pending,
        ))
        await s.commit()
    r = await c.post(f"/api/portfolios/{pid}/archive")
    assert r.status_code == 400
    assert r.json() == {
        "code": "INVALID_ORDER", "message": "Annulla prima gli ordini aperti",
        "details": {"portfolio_id": pid},
    }
    missing = await c.post(f"/api/portfolios/{uuid.uuid4()}/archive")
    assert missing.status_code == 404


async def test_portfolio_save_returns_name_warning(admin):
    """A name with a simulation word is saved, with a warning (never blocked)."""
    c = admin.client
    warned = await _create(c, name="Demo 2")
    assert warned["name"] == "Demo 2"
    assert warned["name_warning"] == "gli agenti vedranno questo nome"
    neutral = await _create(c, name="Alpha")
    assert neutral["name_warning"] is None

    r = await c.patch(f"/api/portfolios/{neutral['id']}", json={"name": "Prova 3"})
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "Prova 3"
    assert r.json()["name_warning"] == "gli agenti vedranno questo nome"
    r = await c.patch(f"/api/portfolios/{warned['id']}", json={"name": "Beta"})
    assert r.json()["name_warning"] is None


async def test_admin_portfolio_dto_has_mode_label(admin):
    """The portal DTO names the broker (mode_label, broker_kind); mode/live_state as before."""
    from smtrading.brokers.live.account import encrypt_live_config
    from smtrading.brokers.models import BrokerLink
    from smtrading.portfolios.models import Portfolio

    c = admin.client
    sim = await _create(c)
    real = await _create(c)
    async with admin.sm() as s:
        link = BrokerLink(
            name="Conto", kind="t212_live", live_state="dry_run", health_failures=0,
            config_encrypted=encrypt_live_config(
                {"api_key": "CANARYKEYID0001", "api_secret": "CANARYSECRET-do-not-use"}),
        )
        s.add(link)
        await s.flush()
        (await s.get(Portfolio, uuid.UUID(real["id"]))).broker_link_id = link.id
        await s.commit()

    listed = {p["id"]: p for p in (await c.get("/api/portfolios", params={"all": 1})).json()}
    fields = ("mode", "live_state", "broker_kind", "mode_label")
    assert tuple(listed[sim["id"]][f] for f in fields) == (
        "simulazione", None, None, "SMTrading (simulato)")
    expected_real = ("paper", "dry_run", "t212_live", "🔴 Trading 212 · reale · prova a secco")
    assert tuple(listed[real["id"]][f] for f in fields) == expected_real
    # owner 09/12: the default list is the general views' — the real-money ones only
    general = [p["id"] for p in (await c.get("/api/portfolios")).json()]
    assert real["id"] in general and sim["id"] not in general
    got = (await c.get(f"/api/portfolios/{real['id']}")).json()
    assert tuple(got[f] for f in fields) == expected_real
    assert sim["mode_label"] == "SMTrading (simulato)" and sim["broker_kind"] is None


# --- composition (plan 13 Task A) ----------------------------------------------------


async def test_composition_cash_only(admin):
    c = admin.client
    pid = (await _create(c, initial_cash="500"))["id"]
    r = await c.get(f"/api/portfolios/{pid}/composition")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["equity_eur"] == "500" and body["cash_eur"] == "500"
    assert body["positions"] == []
    assert body["by_asset_class"] == [
        {"key": "cash", "label": "Contante", "value_eur": "500", "weight_pct": "100"},
    ]
    assert body["by_currency"] == [
        {"key": "EUR", "label": "EUR", "value_eur": "500", "weight_pct": "100"},
    ]
    assert body["as_of"]


async def test_composition_usd_position_in_eur_portfolio(admin, monkeypatch):
    """A USD stock and a USD-quoted crypto in an EUR portfolio: values converted to EUR,
    the cash its own «Contante» slice, the pieces adding up to the valuation equity."""
    from smtrading.engine import service as engine_service
    from smtrading.instruments.market_hours import MarketStatus

    monkeypatch.setattr(engine_service, "market_status",
                        lambda market, at: MarketStatus(market, True, None, None))
    c = admin.client
    pid = uuid.UUID((await _create(c, initial_cash="10000"))["id"])
    await _fill(admin.sm, admin.qs, pid, "AAPL", "buy", "10")
    await _fill(admin.sm, admin.qs, pid, "BTC-USD", "buy", "0.01")
    val = (await c.get(f"/api/portfolios/{pid}/valuation")).json()
    body = (await c.get(f"/api/portfolios/{pid}/composition")).json()

    assert body["equity_eur"] == val["equity_eur"]
    by_symbol = {p["symbol"]: p for p in body["positions"]}
    aapl = by_symbol["AAPL"]
    assert aapl["name"] and aapl["asset_class"] == "us_equity" and aapl["currency"] == "USD"
    assert aapl["market"] and aapl["qty"] == "10"
    assert aapl["last"] == "200.05"
    # 10 x 200.05 USD at 0.8 EUR per USD
    assert aapl["value_eur"] == "1600.4"
    expected_pnl = (D("200.05") - D(aapl["avg_price"])) * 10 * D("0.8")
    assert D(aapl["pnl_eur"]) == expected_pnl.quantize(D("0.01"))
    assert D(aapl["pnl_pct"]) < 0  # bought at the ask, marked at the mid
    assert D(aapl["weight_pct"]) == (D("1600.4") / D(val["equity_eur"]) * 100).quantize(
        D("0.01"))
    # biggest first
    assert [p["symbol"] for p in body["positions"]] == ["AAPL", "BTC-USD"]

    pieces = D(body["cash_eur"]) + sum(D(p["value_eur"]) for p in body["positions"])
    assert abs(pieces - D(body["equity_eur"])) <= D("0.02")
    classes = {g["key"]: g for g in body["by_asset_class"]}
    assert set(classes) == {"us_equity", "crypto", "cash"}
    assert classes["cash"]["label"] == "Contante"
    assert classes["us_equity"]["label"] == "Azioni USA"
    assert classes["cash"]["value_eur"] == body["cash_eur"]
    total_weight = sum(D(g["weight_pct"]) for g in body["by_asset_class"])
    assert abs(total_weight - 100) <= D("0.05")
    currencies = {g["key"]: g for g in body["by_currency"]}
    assert set(currencies) >= {"USD", "EUR"}
    assert D(currencies["USD"]["value_eur"]) >= D("1600.4")


async def test_composition_position_without_quote(admin):
    """No quote and no cached one: value, last, weight and P/L are null («—»), never 0,
    and the equity is unknown; the cash slice still shows."""
    c = admin.client
    pid = uuid.UUID((await _create(c, initial_cash="100000"))["id"])
    await _fill(admin.sm, admin.qs, pid, "BTC-USD", "buy", "0.1")
    saved = admin.qs._quotes.pop("BTC-USD")
    try:
        r = await c.get(f"/api/portfolios/{pid}/composition")
    finally:
        admin.qs._quotes["BTC-USD"] = saved
    assert r.status_code == 200, r.text
    body = r.json()
    (pos,) = body["positions"]
    assert pos["symbol"] == "BTC-USD" and pos["qty"] == "0.1"
    for key in ("last", "value_eur", "weight_pct", "pnl_eur", "pnl_pct"):
        assert pos[key] is None, key
    assert body["equity_eur"] is None
    assert body["unpriced_symbols"] == ["BTC-USD"]
    assert [g["key"] for g in body["by_asset_class"]] == ["cash"]
    assert body["by_asset_class"][0]["weight_pct"] == "100"


async def test_composition_unknown_portfolio(admin):
    r = await admin.client.get(f"/api/portfolios/{uuid.uuid4()}/composition")
    assert r.status_code == 404


async def test_composition_short_and_leveraged(admin, monkeypatch):
    """A short (collateral) and a leveraged long (margin loan): the short has a negative
    value and weight, the net cash slice makes the pieces add up to the equity."""
    from smtrading.engine import service as engine_service
    from smtrading.instruments.market_hours import MarketStatus

    monkeypatch.setattr(engine_service, "market_status",
                        lambda market, at: MarketStatus(market, True, None, None))
    c = admin.client
    pid = uuid.UUID((await _create(c, initial_cash="100000", leverage="2"))["id"])
    await _fill(admin.sm, admin.qs, pid, "AAPL", "sell", "5")
    await _fill(admin.sm, admin.qs, pid, "BTC-USD", "buy", "2.5")
    val = (await c.get(f"/api/portfolios/{pid}/valuation")).json()
    body = (await c.get(f"/api/portfolios/{pid}/composition")).json()
    assert body["equity_eur"] == val["equity_eur"]
    by_symbol = {p["symbol"]: p for p in body["positions"]}
    assert D(by_symbol["AAPL"]["value_eur"]) < 0 and D(by_symbol["AAPL"]["weight_pct"]) < 0
    assert by_symbol["AAPL"]["qty"] == "-5"
    pieces = D(body["cash_eur"]) + sum(D(p["value_eur"]) for p in body["positions"])
    assert abs(pieces - D(body["equity_eur"])) <= D("0.02")


async def test_tradability_of_a_linked_portfolio(admin, monkeypatch):
    """«Strumenti presso il broker» (plan 44): the broker's answer per symbol, the
    universes of the portfolio's approved strategies, the catalog without a broker."""
    from smtrading.activity.models import Decision, DecisionKind
    from smtrading.agents.service import create_agent
    from smtrading.brokers import tradability
    from smtrading.brokers.live.fake import FakeLiveBroker
    from smtrading.brokers.service import create_link, link_portfolio

    fake = FakeLiveBroker(price=D(100))
    monkeypatch.setattr(tradability, "http_client",
                        lambda: httpx.AsyncClient(transport=fake.transport()))
    linked, free = await _create(admin.client), await _create(admin.client)
    async with admin.sm() as s:
        link = await create_link(s, "Conto eToro", "etoro_demo",
                                 {"api_key": "CANARYAPIKEY0001", "user_key": "CANARYUSER-2"})
        await link_portfolio(s, uuid.UUID(linked["id"]), link.id)
        ceo, _ = await create_agent(s, f"ceo-{uuid.uuid4().hex[:6]}")
        s.add(Decision(agent_id=ceo.id, kind=DecisionKind.strategy, summary="ETF USA", subject="ETF USA",
                       portfolio_id=uuid.UUID(linked["id"]), symbols=["SPY", "DIA"],
                       details={"ref": "STR-7", "status": "approvata",
                                "strategy": "sma_cross"}))
        await s.commit()
    r = await admin.client.get(f"/api/portfolios/{linked['id']}/tradability",
                               params={"symbols": "spy,DIA,NOPE-XYZ"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["linked"] is True
    assert body["universes"] == [{"ref": "STR-7", "name": "ETF USA", "symbols": ["SPY", "DIA"]}]
    by = {i["symbol"]: i for i in body["items"]}
    assert list(by) == ["SPY", "DIA", "NOPE-XYZ"]
    assert by["SPY"]["tradable"] is False
    assert by["SPY"]["reason"] == "solo con leva presso il broker"
    assert by["DIA"]["tradable"] is True and by["NOPE-XYZ"]["reason"] == "strumento non trovato"
    r = await admin.client.get(f"/api/portfolios/{free['id']}/tradability",
                               params={"symbols": "SPY"})
    assert r.json()["linked"] is False and r.json()["items"][0]["tradable"] is True
    r = await admin.client.get(f"/api/portfolios/{free['id']}/tradability",
                               params={"symbols": ",".join(f"S{i}" for i in range(60))})
    assert r.status_code == 200 and len(r.json()["items"]) == 60  # no cap (03/12/2026)


# --- portal speed: display freshness, one quote batch, the short dashboard cache -------


async def _real_money(sm, *pids: str) -> None:
    """Links `pids` to a keyless real-money link (nothing real): the general views
    (owner 09/12: only the real-money portfolios) list them."""
    from smtrading.brokers.models import BrokerLink
    from smtrading.portfolios.models import Portfolio

    async with sm() as s:
        link = BrokerLink(name=f"R-{uuid.uuid4().hex[:8]}", kind="alpaca_live", live_state="armed")
        s.add(link)
        await s.flush()
        for pid in pids:
            (await s.get(Portfolio, uuid.UUID(pid))).broker_link_id = link.id
        await s.commit()


def _spy_quotes(qs, monkeypatch) -> list[tuple[list[str], int]]:
    calls: list[tuple[list[str], int]] = []
    real = qs.get_quotes

    async def spy(symbols, *, max_age_s=5):
        calls.append((list(symbols), max_age_s))
        return await real(symbols, max_age_s=max_age_s)

    monkeypatch.setattr(qs, "get_quotes", spy)
    return calls


async def test_read_pages_use_display_freshness_and_one_quote_batch(admin, monkeypatch):
    from smtrading.admin.common import DISPLAY_MAX_AGE_S

    a = await _create(admin.client, "Veloce A")
    b = await _create(admin.client, "Veloce B")
    for pid in (a["id"], b["id"]):
        await admin.client.post(f"/api/portfolios/{pid}/deposit", json={"amount": "100000"})
    await _fill(admin.sm, admin.qs, a["id"], "AAPL", "buy", "1")
    await _fill(admin.sm, admin.qs, b["id"], "BTC-USD", "buy", "1")
    await _real_money(admin.sm, a["id"], b["id"])  # the dashboard and positions list them
    calls = _spy_quotes(admin.qs, monkeypatch)

    r = await admin.client.get("/api/portfolios")
    assert r.status_code == 200
    assert calls == [(["AAPL", "BTC-USD"], DISPLAY_MAX_AGE_S)]  # one batch for the list
    valued = {p["name"]: p["equity_eur"] is not None for p in r.json()}
    assert valued["Veloce A"] and valued["Veloce B"]

    for path in ("/api/dashboard", "/api/positions/open", f"/api/portfolios/{a['id']}",
                 f"/api/portfolios/{a['id']}/valuation"):
        calls.clear()
        assert (await admin.client.get(path)).status_code == 200, path
        assert calls and all(age == DISPLAY_MAX_AGE_S for _, age in calls), (path, calls)

    calls.clear()  # an order preview keeps the engine's freshness
    await admin.client.post(f"/api/portfolios/{a['id']}/orders/preview", json={
        "symbol": "AAPL", "side": "buy", "type": "market", "qty": "1"})
    assert calls and all(age == 5 for _, age in calls), calls


async def test_dashboard_cached_briefly_and_dropped_on_writes_and_events(admin, monkeypatch):
    from smtrading.events import publish_event

    pid = (await _create(admin.client, "Cache"))["id"]
    other = (await _create(admin.client, "Altro"))["id"]
    await admin.client.post(f"/api/portfolios/{pid}/deposit", json={"amount": "1000"})
    await _fill(admin.sm, admin.qs, pid, "AAPL", "buy", "1")
    await _real_money(admin.sm, pid)  # the dashboard values the general views' only
    calls = _spy_quotes(admin.qs, monkeypatch)
    first = (await admin.client.get("/api/dashboard")).json()
    n = len(calls)
    assert n >= 1
    # N tabs at once: one computation
    bodies = await asyncio.gather(*(admin.client.get("/api/dashboard") for _ in range(5)))
    assert all(b.json() == first for b in bodies) and len(calls) == n

    # an admin write drops it (a deposit on a simulated portfolio: a real-money one
    # would ask the broker)
    r = await admin.client.post(f"/api/portfolios/{other}/deposit", json={"amount": "10"})
    assert r.status_code == 200, r.text
    await admin.client.get("/api/dashboard")
    assert len(calls) > n

    # an event from anyone (worker fill, agent order) drops it too
    n = len(calls)
    redis = aioredis.from_url(admin.redis_url)
    try:
        await publish_event(redis, "order.filled", {"portfolio_id": pid})
    finally:
        await redis.aclose()
    await admin.client.get("/api/dashboard")
    assert len(calls) > n


async def test_brief_list_names_every_portfolio_without_valuing_them(admin, monkeypatch):
    """Revisione 15/12 (2·M1, I4): Commissioni and Registro reale only need names, so
    `brief=1` lists every portfolio, archived too, with id, name, code and status, and
    values none (36 archived portfolios were valued to fill a dropdown)."""
    from smtrading.admin import routes_portfolios

    c = admin.client
    live = await _create(c)
    gone = await _create(c)
    assert (await c.post(f"/api/portfolios/{gone['id']}/archive")).status_code == 200

    async def no_valuation(*a, **k):
        raise AssertionError("brief must not value a portfolio")

    monkeypatch.setattr(routes_portfolios, "_summary", no_valuation)
    r = await c.get("/api/portfolios", params={"brief": 1})
    assert r.status_code == 200, r.text
    by_id = {x["id"]: x for x in r.json()}
    assert set(by_id[live["id"]]) == {"id", "name", "code", "status", "real"}
    assert by_id[live["id"]]["status"] == "active" and by_id[live["id"]]["real"] is False
    assert by_id[gone["id"]]["status"] == "archived"
    assert by_id[gone["id"]]["name"] == gone["name"]
