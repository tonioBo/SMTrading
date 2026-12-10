"""«Movimenti dei conti reali» (Matteo, 10/12): the list, the accounts' last read, the two
switches, «Registra» once and «Ignora» with a reason; viewers read only. The portal's
deposits and withdrawals on a real portfolio are told on Telegram (spec point 3)."""

import asyncio
import uuid
from datetime import date
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.brokers.live.account import LIVE_AAD, account_fingerprint
from smtrading.brokers.live.fake import FakeLiveBroker
from smtrading.brokers.live.gate import make_live_client
from smtrading.brokers.live.models import CashMovement
from smtrading.brokers.models import BrokerLink
from smtrading.common.config import get_settings
from smtrading.common.crypto import encrypt_json
from smtrading.common.db import make_engine
from smtrading.events import discard_post_commit
from smtrading.ledger.models import Journal, JournalType
from smtrading.portfolios.service import create_portfolio
from smtrading.telegram.models import TelegramOutbox
from smtrading.telegram.outbox import loud_at_night

D = Decimal
PASSWORD = "correct-horse-battery"
FIFTY = Decimal(50)
CFG = {"key_id": "KID-CANARY-0001", "secret_key": "SEC-CANARY-0002"}


async def _login(app, email: str) -> httpx.AsyncClient:
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    r = await client.post("/api/auth/login", json={"email": email, "password": PASSWORD})
    assert r.status_code == 200
    client.headers["X-CSRF-Token"] = client.cookies["smt_csrf"]
    return client


@pytest.fixture
async def api(fresh_db, redis_url, monkeypatch):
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
    admin, viewer = (f"{r}-{uuid.uuid4().hex[:8]}@example.com" for r in ("admin", "viewer"))
    async with sm() as s:
        await run_seed(s)
        s.add(AdminUser(email=admin, password_hash=await hash_password(PASSWORD)))
        s.add(AdminUser(email=viewer, password_hash=await hash_password(PASSWORD),
                        role="viewer"))
        link = BrokerLink(name="Alpaca reale", kind="alpaca_live", enabled=True,
                          status="ok", live_state="armed",
                          config_encrypted=encrypt_json(CFG, "test-master-key", aad=LIVE_AAD),
                          account_fingerprint=account_fingerprint("alpaca_live",
                                                                  "fake-alpaca-account"))
        s.add(link)
        await s.flush()
        p = await create_portfolio(s, name="Reale", initial_cash=D(100),
                                   base_currency="USD")
        p.broker_link_id = link.id
        paper = await create_portfolio(s, name="Prova", initial_cash=D(100),
                                       base_currency="USD")
        discard_post_commit(s)
        await s.commit()
        pid, paper_id, link_id = p.id, paper.id, link.id

    qs = FakeMarketData()
    qs.set_fx("EUR", "USD", D("1.25"))
    app = create_app(runtime_factory=lambda sm_, redis: McpRuntime(sm_, redis, qs, qs))
    fake = FakeLiveBroker()
    app.state.live_http_factory = lambda lid: make_live_client(sm, lid,
                                                               inner=fake.transport())
    started, stop = asyncio.Event(), asyncio.Event()

    async def run_lifespan():
        async with app.router.lifespan_context(app):
            started.set()
            await stop.wait()

    lifespan = asyncio.create_task(run_lifespan())
    await asyncio.wait_for(started.wait(), 15)
    try:
        clients = [await _login(app, admin), await _login(app, viewer)]

        class NS:
            pass

        ns = NS()
        ns.admin, ns.viewer, ns.sm = clients[0], clients[1], sm
        ns.pid, ns.paper_id, ns.link_id, ns.email = pid, paper_id, link_id, admin
        yield ns
        for c in clients:
            await c.aclose()
    finally:
        stop.set()
        await lifespan
        await engine.dispose()


async def _movement(api, *, kind="CSD", category="versamento", amount=FIFTY,
                    status="da_registrare", broker_id=None) -> int:
    async with api.sm() as s:
        row = CashMovement(link_id=api.link_id, broker_id=broker_id or uuid.uuid4().hex,
                           kind=kind, category=category, day=date(2026, 12, 9),
                           amount=amount, currency="USD", status=status)
        s.add(row)
        await s.commit()
        return row.id


async def _messages(api) -> list[str]:
    async with api.sm() as s:
        return list(await s.scalars(select(TelegramOutbox.text).order_by(TelegramOutbox.id)))


async def test_list_filters_and_status(api):
    a = await _movement(api, kind="INT", category="interessi", amount=D("1.5"))
    b = await _movement(api, kind="UNEXPLAINED", category="non_spiegato", amount=D(-20))
    r = await api.viewer.get("/api/cash-movements")
    assert r.status_code == 200
    assert [m["id"] for m in r.json()] == [b, a]
    assert r.json()[0]["link_name"] == "Alpaca reale"
    r = await api.viewer.get("/api/cash-movements", params={"category": "interessi"})
    assert [m["id"] for m in r.json()] == [a]
    r = await api.viewer.get("/api/cash-movements", params={"category": "boh"})
    assert r.status_code == 400
    status = (await api.viewer.get("/api/cash-movements/status")).json()
    assert status["settings"] == {"alerts": True, "auto_book": True, "ceo": True}
    [acct] = status["accounts"]
    assert acct["name"] == "Alpaca reale" and acct["last_read_at"] is None
    assert acct["portfolios"] == [{"id": str(api.pid), "name": "Reale"}]


async def test_viewer_cannot_write(api):
    mid = await _movement(api)
    assert (await api.viewer.post(f"/api/cash-movements/{mid}/register",
                                  json={})).status_code == 403
    assert (await api.viewer.post(f"/api/cash-movements/{mid}/ignore",
                                  json={"reason": "x"})).status_code == 403
    assert (await api.viewer.put("/api/cash-movements/settings",
                                 json={"alerts": False})).status_code == 403


async def test_switches(api):
    r = await api.admin.put("/api/cash-movements/settings", json={"auto_book": False})
    assert r.json() == {"alerts": True, "auto_book": False, "ceo": True}
    r = await api.admin.put("/api/cash-movements/settings", json={"alerts": False})
    assert r.json() == {"alerts": False, "auto_book": False, "ceo": True}
    r = await api.admin.put("/api/cash-movements/settings", json={"ceo": False})
    assert r.json() == {"alerts": False, "auto_book": False, "ceo": False}
    status = (await api.viewer.get("/api/cash-movements/status")).json()
    assert status["settings"] == {"alerts": False, "auto_book": False, "ceo": False}


async def test_register_once(api):
    mid = await _movement(api, amount=D(50))
    headers = {"Idempotency-Key": "k-1"}
    r = await api.admin.post(f"/api/cash-movements/{mid}/register", json={}, headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "abbinato" and body["portfolio_name"] == "Reale"
    assert body["resolved_by"] == api.email and body["journal_id"]
    again = await api.admin.post(f"/api/cash-movements/{mid}/register", json={},
                                 headers=headers)
    assert again.json() == body  # replayed
    r = await api.admin.post(f"/api/cash-movements/{mid}/register", json={})
    assert r.status_code == 400  # already handled
    async with api.sm() as s:
        types = list(await s.scalars(select(Journal.type).where(
            Journal.reason.like("%[%"))))
        assert types == [JournalType.DEPOSIT]


async def test_register_income_and_debit(api):
    inc = await _movement(api, kind="INT", category="interessi", amount=D("0.42"))
    r = await api.admin.post(f"/api/cash-movements/{inc}/register", json={})
    assert r.status_code == 200
    out = await _movement(api, kind="UNEXPLAINED", category="non_spiegato", amount=D(-500))
    r = await api.admin.post(f"/api/cash-movements/{out}/register", json={})
    assert r.status_code == 400 and "non copre" in r.json()["message"]
    async with api.sm() as s:
        j = await s.scalar(select(Journal).where(Journal.type == JournalType.INTEREST))
        assert j.author_type == "admin"


async def test_register_needs_a_linked_portfolio(api):
    mid = await _movement(api)
    r = await api.admin.post(f"/api/cash-movements/{mid}/register",
                             json={"portfolio_id": str(api.paper_id)})
    assert r.status_code == 400 and "non è collegato" in r.json()["message"]


async def test_ignore_keeps_the_reason(api):
    mid = await _movement(api, status="solo_avviso")
    r = await api.admin.post(f"/api/cash-movements/{mid}/ignore", json={"reason": "  "})
    assert r.status_code == 400
    r = await api.admin.post(f"/api/cash-movements/{mid}/ignore",
                             json={"reason": "bonifico di prova del broker"})
    assert r.status_code == 200
    assert r.json()["status"] == "ignorato"
    assert r.json()["note"] == "bonifico di prova del broker"
    r = await api.admin.post(f"/api/cash-movements/{mid}/register", json={})
    assert r.status_code == 400


async def test_portal_deposit_on_real_portfolio_is_told(api):
    r = await api.admin.post(f"/api/portfolios/{api.pid}/deposit",
                             json={"amount": "50", "currency": "USD"})
    assert r.status_code == 200, r.text
    r = await api.admin.post(f"/api/portfolios/{api.pid}/withdraw",
                             json={"amount": "20", "currency": "USD"})
    assert r.status_code == 200, r.text
    r = await api.admin.post(f"/api/portfolios/{api.paper_id}/deposit",
                             json={"amount": "50", "currency": "USD"})
    assert r.status_code == 200
    texts = await _messages(api)
    assert len(texts) == 2
    assert texts[0].startswith("💶 MOVIMENTO DI SOLDI · Versamento registrato dal portale"
                               " +50,00 USD")
    assert "Prelievo registrato dal portale −20,00 USD" in texts[1]
    assert loud_at_night(TelegramOutbox(category="live", text=texts[0]))
    await api.admin.put("/api/cash-movements/settings", json={"alerts": False})
    await api.admin.post(f"/api/portfolios/{api.pid}/withdraw",
                         json={"amount": "5", "currency": "USD"})
    assert len(await _messages(api)) == 2


async def _events(api) -> list:
    from smtrading.activity.models import Activity

    async with api.sm() as s:
        return list(await s.scalars(select(Activity).where(Activity.type == "cash.movement")
                                    .order_by(Activity.id)))


async def test_register_tells_the_agents_once(api):
    mid = await _movement(api, amount=D(50))
    r = await api.admin.post(f"/api/cash-movements/{mid}/register", json={})
    assert r.status_code == 200, r.text
    assert "ceo_status" in r.json() and "ceo_issue_identifier" in r.json()
    [ev] = await _events(api)
    assert ev.level == "warning" and ev.portfolio_id == api.pid
    assert ev.data["source"] == "pannello" and ev.data["movement_id"] == mid


async def test_portal_moves_on_real_portfolio_tell_the_agents(api):
    from smtrading.activity.models import Activity

    for path, amount in (("deposit", "50"), ("withdraw", "20")):
        r = await api.admin.post(f"/api/portfolios/{api.pid}/{path}",
                                 json={"amount": amount, "currency": "USD"})
        assert r.status_code == 200, r.text
    r = await api.admin.post(f"/api/portfolios/{api.paper_id}/deposit",
                             json={"amount": "50", "currency": "USD"})
    assert r.status_code == 200
    events = await _events(api)
    assert [(e.portfolio_id, e.data["category"], e.data["source"]) for e in events] == [
        (api.pid, "versamento", "portale"), (api.pid, "prelievo", "portale")]
    async with api.sm() as s:  # the plain activity only for the paper portfolio
        plain = list(await s.scalars(select(Activity.portfolio_id).where(
            Activity.type == "portfolio.cash", Activity.data["amount"].astext.in_(
                ["50", "20", "50.00", "20.00"]))))
    assert plain == [api.paper_id]
