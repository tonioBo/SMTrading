"""Money moving on the real accounts (spec 2026-12-10-movimenti-soldi-conti-reali-design.md):
Alpaca cash activities alerted and booked once, matched with the ledger, the first run
silent, a read error told once; the portal's deposits on a real portfolio alerted.

The real AlpacaLiveAdapter on the FakeLiveBroker transport behind the live gate
(`make_live_client(..., inner=...)`): no real broker is ever called."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.brokers.cash_movements import MONEY_HEAD, watch_cash_movements
from smtrading.brokers.live.account import LIVE_AAD, account_fingerprint
from smtrading.brokers.live.fake import FakeLiveBroker
from smtrading.brokers.live.gate import make_live_client
from smtrading.brokers.live.models import CashMovementWatch
from smtrading.brokers.models import BrokerLink
from smtrading.common.crypto import encrypt_json
from smtrading.common.db import make_engine
from smtrading.engine.quotesource import FakeQuoteSource
from smtrading.ledger.models import (
    Account,
    AccountBalance,
    AccountKind,
    Journal,
    JournalLine,
    JournalType,
)
from smtrading.portfolios.service import create_portfolio, deposit
from smtrading.seed import run_seed
from smtrading.telegram.models import TelegramOutbox
from smtrading.telegram.outbox import LIVE_CATEGORY, loud_at_night

D = Decimal
NOW = datetime(2026, 12, 10, 15, 0, tzinfo=UTC)
CFG = {"key_id": "KID-CANARY-0001", "secret_key": "SEC-CANARY-0002"}


@pytest.fixture(autouse=True)
def _env(monkeypatch, pg_url, redis_url):
    monkeypatch.setenv("SMT_DATABASE_URL", pg_url)
    monkeypatch.setenv("SMT_REDIS_URL", redis_url)
    monkeypatch.setenv("SMT_MASTER_KEY", "test-master-key")
    monkeypatch.setenv("SMT_ADMIN_EMAIL", "admin@example.com")
    monkeypatch.setenv("SMT_ADMIN_PASSWORD", "test-password")


@pytest.fixture
async def maker(fresh_db):
    engine = make_engine(fresh_db)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    async with sm() as s:
        await run_seed(s)
        await s.commit()
    yield sm
    await engine.dispose()


@pytest.fixture
def qs():
    q = FakeQuoteSource()
    q.set_fx("EUR", "USD", D("1.25"))
    return q


class Broker:
    """The fake account, the methods that reached it and a switch to fail the reads."""

    def __init__(self, maker) -> None:
        self.fake = FakeLiveBroker()
        self.methods: list[str] = []
        self.fail = False
        self.maker = maker
        transport = self.fake.transport()
        outer = self

        class _Spy(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request):
                outer.methods.append(request.method)
                if outer.fail:
                    return httpx.Response(503, json={"message": "down"})
                return await transport.handle_async_request(request)

        self._spy = _Spy

    def factory(self, link_id):
        return make_live_client(self.maker, link_id, inner=self._spy())

    async def run(self, qs) -> int:
        return await watch_cash_movements(self.maker, qs, now=NOW,
                                          live_http_factory=self.factory)


async def live_link(maker, kind="alpaca_live", *, portfolios=1, cash=D(100)):
    async with maker() as s:
        link = BrokerLink(name=f"Reale-{uuid.uuid4().hex[:6]}", kind=kind, enabled=True,
                          status="ok", live_state="armed",
                          config_encrypted=encrypt_json(CFG, "test-master-key",
                                                        aad=LIVE_AAD),
                          account_fingerprint=account_fingerprint(kind, "acct"))
        s.add(link)
        await s.flush()
        pids = []
        for _ in range(portfolios):
            p = await create_portfolio(s, name=f"P-{uuid.uuid4().hex[:8]}",
                                       initial_cash=cash, base_currency="USD")
            p.broker_link_id = link.id
            pids.append(p.id)
        await s.commit()
        return link.id, pids


async def usd_cash(maker, pid) -> Decimal:
    async with maker() as s:
        return await s.scalar(
            select(AccountBalance.balance)
            .join(Account, AccountBalance.account_id == Account.id)
            .where(Account.portfolio_id == pid, Account.asset == "USD",
                   Account.kind == AccountKind.cash)) or D(0)


async def journals(maker, pid) -> list[tuple[JournalType, Decimal, str, str | None]]:
    async with maker() as s:
        rows = await s.execute(
            select(Journal.type, JournalLine.quantity, Journal.author_type,
                   Journal.author_id)
            .join(JournalLine, JournalLine.journal_id == Journal.id)
            .join(Account, Account.id == JournalLine.account_id)
            .where(Account.portfolio_id == pid, Account.kind == AccountKind.cash)
            .order_by(Journal.seq))
        return [tuple(r) for r in rows]


async def messages(maker) -> list[TelegramOutbox]:
    async with maker() as s:
        return list(await s.scalars(select(TelegramOutbox).order_by(TelegramOutbox.id)))


async def seeded(broker, qs):
    """The first run with no past activity: nothing told, the link seeded."""
    assert await broker.run(qs) == 0
    assert await messages(broker.maker) == []


async def test_first_run_lists_only_what_the_ledger_lacks(maker, qs):
    broker = Broker(maker)
    _, [pid] = await live_link(maker, cash=D(100))
    broker.fake.alpaca_cash_activity("CSD", D(100), "2026-12-05")  # the initial deposit
    broker.fake.alpaca_cash_activity("INT", D("0.42"), "2026-12-06")
    assert await broker.run(qs) == 0
    [msg] = await messages(maker)
    assert msg.category == LIVE_CATEGORY and not loud_at_night(msg)
    assert "Movimenti passati letti: 2; già nel registro: 1." in msg.text
    assert "06/12/2026 Interessi +0,42 USD" in msg.text
    assert "Versamento" not in msg.text
    assert await journals(maker, pid) == [(JournalType.DEPOSIT, D(100), "admin", None)]
    # nothing new: nothing told, nothing booked
    assert await broker.run(qs) == 0
    assert len(await messages(maker)) == 1
    assert set(broker.methods) == {"GET"}


async def test_new_activities_booked_once_and_alerted(maker, qs):
    broker = Broker(maker)
    _, [pid] = await live_link(maker, cash=D(100))
    await seeded(broker, qs)
    broker.fake.alpaca_cash_activity("CSD", D(500), "2026-12-09")
    broker.fake.alpaca_cash_activity("CSW", D(-200), "2026-12-09")
    broker.fake.alpaca_cash_activity("INT", D("1.23"), "2026-12-10")
    broker.fake.alpaca_cash_activity("DIV", D(3), "2026-12-10", symbol="MSFT")
    broker.fake.alpaca_cash_activity("DIVNRA", D("-0.45"), "2026-12-10", symbol="MSFT")
    assert await broker.run(qs) == 5
    assert await usd_cash(maker, pid) == D("403.78")
    rows = (await journals(maker, pid))[1:]
    assert rows == [
        (JournalType.DEPOSIT, D(500), "system", "cash_movement"),
        (JournalType.WITHDRAWAL, D(-200), "system", "cash_movement"),
        (JournalType.INTEREST, D("1.23"), "system", "cash_movement"),
        (JournalType.DIVIDEND, D(3), "system", "cash_movement"),
        (JournalType.DIVIDEND, D("-0.45"), "system", "cash_movement"),
    ]
    msgs = await messages(maker)
    assert len(msgs) == 5 and all(loud_at_night(m) for m in msgs)
    assert msgs[0].text.startswith(f"{MONEY_HEAD} · Versamento +500,00 USD")
    assert "Registrato da solo come versamento" in msgs[0].text
    assert msgs[1].text.startswith(f"{MONEY_HEAD} · Prelievo −200,00 USD")
    assert msgs[3].text.startswith(f"{MONEY_HEAD} · Dividendo MSFT +3,00 USD")
    # never twice
    assert await broker.run(qs) == 0
    assert len(await messages(maker)) == 5
    assert set(broker.methods) == {"GET"}


async def test_portal_entry_matched_not_duplicated(maker, qs):
    broker = Broker(maker)
    _, [pid] = await live_link(maker, cash=D(100))
    await seeded(broker, qs)
    async with maker() as s:
        await deposit(s, pid, D(300), "USD", author_id="admin@example.com")
        await s.commit()
    broker.fake.alpaca_cash_activity("CSD", D(300), "2026-12-08")
    broker.fake.alpaca_cash_activity("CSD", D(300), "2026-12-09")  # a second one: booked
    assert await broker.run(qs) == 1
    assert await usd_cash(maker, pid) == D(700)
    first, second = await messages(maker)
    assert "Già nel registro" in first.text
    assert "Registrato da solo" in second.text


async def test_dividend_already_booked_is_matched(maker, qs):
    broker = Broker(maker)
    _, [pid] = await live_link(maker, cash=D(100))
    await seeded(broker, qs)
    from smtrading.corporate.interest import account_id
    from smtrading.ledger.service import LineSpec, post_journal

    async with maker() as s:
        await post_journal(s, type=JournalType.DIVIDEND, lines=[
            LineSpec(await account_id(s, pid, "USD", AccountKind.cash), D("2.50")),
            LineSpec(await account_id(s, None, "USD", AccountKind.system_equity),
                     D("-2.50"))], author_type="system", author_id="corporate")
        await s.commit()
    broker.fake.alpaca_cash_activity("DIV", D("2.50"), "2026-12-10", symbol="KO")
    assert await broker.run(qs) == 0
    assert await usd_cash(maker, pid) == D("102.50")
    [msg] = await messages(maker)
    assert "Già nel registro" in msg.text


async def test_two_portfolios_alert_only(maker, qs):
    broker = Broker(maker)
    _, pids = await live_link(maker, portfolios=2)
    await seeded(broker, qs)
    broker.fake.alpaca_cash_activity("CSD", D(50), "2026-12-10")
    assert await broker.run(qs) == 0
    assert [await usd_cash(maker, p) for p in pids] == [D(100), D(100)]
    [msg] = await messages(maker)
    assert loud_at_night(msg)
    assert "Non registrato: più portafogli collegati al conto" in msg.text
    assert "Per registrarlo: portale → Portafogli" in msg.text


async def test_withdrawal_beyond_cash_alert_only(maker, qs):
    broker = Broker(maker)
    _, [pid] = await live_link(maker, cash=D(100))
    await seeded(broker, qs)
    broker.fake.alpaca_cash_activity("CSW", D(-150), "2026-12-10")
    assert await broker.run(qs) == 0
    assert await usd_cash(maker, pid) == D(100)
    [msg] = await messages(maker)
    assert "non copre 150,00 USD" in msg.text
    assert f"Preleva (/portafogli/{pid})" in msg.text


async def test_read_error_told_once_and_other_links_go_on(maker, qs):
    bad, good = Broker(maker), Broker(maker)
    bad_id, _ = await live_link(maker)
    good_id, [good_pid] = await live_link(maker)

    def factory(link_id):
        return (bad if link_id == bad_id else good).factory(link_id)

    bad.fail = True

    async def run():
        return await watch_cash_movements(maker, qs, now=NOW, live_http_factory=factory)

    await run()
    good.fake.alpaca_cash_activity("CSD", D(10), "2026-12-10")
    assert await run() == 1
    msgs = await messages(maker)
    errors = [m for m in msgs if "non riesco a controllare" in m.text]
    assert len(errors) == 1 and not loud_at_night(errors[0])
    assert await usd_cash(maker, good_pid) == D(110)
    bad.fail = False
    await run()
    async with maker() as s:
        watch = await s.get(CashMovementWatch, bad_id)
        assert watch.error_since is None and watch.seeded_at is not None


async def test_paper_links_are_left_out(maker, qs):
    broker = Broker(maker)
    async with maker() as s:
        s.add(BrokerLink(name="paper", kind="alpaca_paper", enabled=True, status="ok",
                         config_encrypted=encrypt_json(CFG, "test-master-key")))
        await s.commit()
    assert await broker.run(qs) == 0
    assert broker.methods == []
