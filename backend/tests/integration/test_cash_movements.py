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

from smtrading.brokers.cash_movements import MONEY_HEAD, save_settings, watch_cash_movements
from smtrading.brokers.live.account import LIVE_AAD, account_fingerprint, encrypt_live_config
from smtrading.brokers.live.fake import FakeLiveBroker
from smtrading.brokers.live.gate import make_live_client
from smtrading.brokers.live.models import CashMovement, CashMovementWatch
from smtrading.brokers.models import BrokerLink
from smtrading.common.crypto import encrypt_json
from smtrading.common.db import make_engine
from smtrading.corporate.interest import account_id
from smtrading.engine.quotesource import FakeQuoteSource
from smtrading.ledger.models import (
    Account,
    AccountBalance,
    AccountKind,
    Journal,
    JournalLine,
    JournalType,
)
from smtrading.ledger.service import LineSpec, post_journal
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


async def live_link(maker, kind="alpaca_live", *, portfolios=1, cash=Decimal(100)):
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


async def movements(maker) -> list[tuple[str, str, Decimal, str]]:
    """(kind, category, amount, status) of every movement row, oldest first."""
    async with maker() as s:
        rows = await s.execute(select(CashMovement.kind, CashMovement.category,
                                      CashMovement.amount, CashMovement.status)
                               .order_by(CashMovement.id))
        return [tuple(r) for r in rows]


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
    assert await movements(maker) == [("CSD", "versamento", D(100), "abbinato"),
                                      ("INT", "interessi", D("0.42"), "da_registrare")]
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
    assert [r[3] for r in await movements(maker)] == ["registrato"] * 5
    assert [r[1] for r in await movements(maker)] == [
        "versamento", "prelievo", "interessi", "dividendo", "dividendo"]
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
    assert [r[3] for r in await movements(maker)] == ["da_registrare"]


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


async def test_switches_auto_book_and_alerts(maker, qs):
    broker = Broker(maker)
    _, [pid] = await live_link(maker, cash=D(100))
    await seeded(broker, qs)
    async with maker() as s:
        await save_settings(s, auto_book=False)
        await s.commit()
    broker.fake.alpaca_cash_activity("CSD", D(40), "2026-12-10")
    assert await broker.run(qs) == 0
    assert await usd_cash(maker, pid) == D(100)
    [msg] = await messages(maker)
    assert "Registrazione automatica spenta" in msg.text
    async with maker() as s:
        await save_settings(s, alerts=False, auto_book=True)
        await s.commit()
    broker.fake.alpaca_cash_activity("CSD", D(60), "2026-12-10")
    assert await broker.run(qs) == 1
    assert len(await messages(maker)) == 1  # alerts off: nothing more told
    assert [r[3] for r in await movements(maker)] == ["da_registrare", "registrato"]


async def test_odd_amount_is_alert_only(maker, qs):
    broker = Broker(maker)
    await live_link(maker)
    await seeded(broker, qs)
    broker.fake.alpaca_cash_activity("INT", D("0.0042"), "2026-12-10")
    assert await broker.run(qs) == 0
    [msg] = await messages(maker)
    assert "importo con più decimali" in msg.text
    assert [r[3] for r in await movements(maker)] == ["solo_avviso"]


async def test_read_error_told_once_and_other_links_go_on(maker, qs):
    bad, good = Broker(maker), Broker(maker)
    bad_id, _ = await live_link(maker)
    _, [good_pid] = await live_link(maker)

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
    async with maker() as s:
        watch = await s.get(CashMovementWatch, bad_id)
        assert watch.last_outcome == "errore" and "503" in watch.last_error
    assert await usd_cash(maker, good_pid) == D(110)
    bad.fail = False
    await run()
    async with maker() as s:
        watch = await s.get(CashMovementWatch, bad_id)
        assert watch.error_since is None and watch.seeded_at is not None
        assert watch.last_error is None and watch.last_read_at == NOW


async def test_paper_links_are_left_out(maker, qs):
    broker = Broker(maker)
    async with maker() as s:
        s.add(BrokerLink(name="paper", kind="alpaca_paper", enabled=True, status="ok",
                         config_encrypted=encrypt_json(CFG, "test-master-key")))
        await s.commit()
    assert await broker.run(qs) == 0
    assert broker.methods == []


# --- eToro: no list of movements, a cash change nobody explains is deduced (spec point 2) ---

ETORO_CFG = {"api_key": "CANARYETOROAPI0001", "user_key": "CANARYETOROUSER-real-do-not-use"}


async def etoro_link(maker, cash=Decimal(1000)):
    async with maker() as s:
        link = BrokerLink(name=f"eToro-{uuid.uuid4().hex[:6]}", kind="etoro_live",
                          enabled=True, status="ok", live_state="armed",
                          config_encrypted=encrypt_live_config(ETORO_CFG))
        s.add(link)
        await s.flush()
        p = await create_portfolio(s, name=f"P-{uuid.uuid4().hex[:8]}",
                                   initial_cash=cash, base_currency="USD")
        p.broker_link_id = link.id
        await s.commit()
        return link.id, p.id


@pytest.fixture
def broker(maker):
    return Broker(maker)


async def test_unexplained_credit_change_told_after_two_reads(maker, qs, broker):
    link_id, pid = await etoro_link(maker)
    env = broker.fake.etoro["real"]
    await broker.run(qs)  # baseline
    assert await messages(maker) == []
    env.credit += D(250)
    await broker.run(qs)  # first sight: pending
    assert await messages(maker) == []
    await broker.run(qs)  # confirmed
    [msg] = await messages(maker)
    assert loud_at_night(msg)
    assert "movimento di cassa non spiegato +250,00 USD" in msg.text
    assert f"Deposita (/portafogli/{pid})" in msg.text
    async with maker() as s:
        [row] = list(await s.scalars(select(CashMovement)))
        assert (row.kind, row.category, row.amount, row.status) == (
            "UNEXPLAINED", "non_spiegato", D(250), "da_registrare")
        watch = await s.get(CashMovementWatch, link_id)
        assert watch.pending_gap is None and watch.last_outcome.startswith("movimento")
    assert await usd_cash(maker, pid) == D(1000)  # nothing booked
    await broker.run(qs)
    assert len(await messages(maker)) == 1
    assert set(broker.methods) == {"GET"}


async def test_a_change_our_ledger_explains_is_quiet(maker, qs, broker):
    _, pid = await etoro_link(maker)
    env = broker.fake.etoro["real"]
    await broker.run(qs)
    env.credit -= D(12)  # a fee the broker took ...
    async with maker() as s:  # ... and that we booked
        await post_journal(s, type=JournalType.FEE, lines=[
            LineSpec(await account_id(s, pid, "USD", AccountKind.cash), D(-12)),
            LineSpec(await account_id(s, None, "USD", AccountKind.system_fees), D(12))],
            author_type="system", author_id="test")
        await s.commit()
    await broker.run(qs)
    await broker.run(qs)
    assert await messages(maker) == []


async def test_a_blip_that_goes_away_is_quiet(maker, qs, broker):
    await etoro_link(maker)
    env = broker.fake.etoro["real"]
    await broker.run(qs)
    env.credit += D(80)
    await broker.run(qs)
    env.credit -= D(80)
    await broker.run(qs)
    await broker.run(qs)
    assert await messages(maker) == []


async def test_the_existing_read_leaves_etoro_prices_for_the_link(maker, qs, broker, redis_url):
    from redis.asyncio import Redis

    from smtrading.brokers import etoro_marks
    from smtrading.brokers.etoro_core import instrument_cache

    link_id, _ = await etoro_link(maker)
    env = broker.fake.etoro["real"]
    env.positions[7001] = {
        "positionID": 7001, "instrumentID": 9901, "isBuy": True, "units": D(2),
        "openRate": D("60.5"), "leverage": 1, "mirrorID": 0, "settlementTypeID": 1,
        "unrealizedPnL": {"closeRate": D("61.73"), "closeConversionRate": D("1.17"),
                          "timestamp": "2026-12-10T15:00:00Z"}}
    env.credit -= D(121)  # what the position cost
    instrument_cache("real").reverse[9901] = "XDWH.DE"
    r = Redis.from_url(redis_url)
    etoro_marks.install(r)
    try:
        await broker.run(qs)
        assert broker.methods == ["GET"]  # the account read only: nothing of its own
        assert await etoro_marks.fresh(r, link_id) == {"XDWH.DE": D("61.73")}
    finally:
        etoro_marks.install(None)
        await r.delete(etoro_marks.key(link_id))
        await r.aclose()


async def test_first_read_with_a_gap_is_told_once(maker, qs, broker):
    link_id, _ = await etoro_link(maker)
    env = broker.fake.etoro["real"]
    env.credit += D("45.78")  # eToro holds more than our ledger explains from the start
    await broker.run(qs)
    [msg] = await messages(maker)
    assert not loud_at_night(msg)
    assert "eToro" in msg.text and "+45,78 USD" in msg.text
    assert "Non la registro da solo" in msg.text
    assert "«Movimenti dei conti reali»" in msg.text
    async with maker() as s:
        watch = await s.get(CashMovementWatch, link_id)
        assert watch.baseline_gap == D("45.78")
        assert watch.last_outcome == "differenza iniziale non spiegata +45,78 USD"
    await broker.run(qs)
    await broker.run(qs)
    assert len(await messages(maker)) == 1  # never repeated
    async with maker() as s:
        watch = await s.get(CashMovementWatch, link_id)
        assert watch.last_outcome == "differenza iniziale non spiegata +45,78 USD"
    assert await movements(maker) == []  # nothing booked nor listed


async def test_first_read_with_less_cash_at_the_broker(maker, qs, broker):
    await etoro_link(maker)
    broker.fake.etoro["real"].credit -= D(20)
    await broker.run(qs)
    [msg] = await messages(maker)
    assert "−20,00 USD" in msg.text and "meno" in msg.text


async def test_first_read_within_tolerance_is_quiet(maker, qs, broker):
    link_id, _ = await etoro_link(maker)
    broker.fake.etoro["real"].credit += D("0.30")
    await broker.run(qs)
    await broker.run(qs)
    assert await messages(maker) == []
    async with maker() as s:
        watch = await s.get(CashMovementWatch, link_id)
        assert watch.last_outcome == "ok, cassa spiegata"


async def test_a_reset_after_the_correction_rebaselines_silently(maker, qs, broker):
    link_id, _ = await etoro_link(maker)
    broker.fake.etoro["real"].credit += D("45.78")
    await broker.run(qs)
    assert len(await messages(maker)) == 1  # the first read's difference, told once
    async with maker() as s:  # what etoro-cash-to-usd --apply leaves
        watch = await s.get(CashMovementWatch, link_id)
        watch.baseline_gap = watch.pending_gap = None
        watch.last_outcome = "riferimento da rifissare dopo la correzione"
        await s.commit()
    broker.fake.etoro["real"].credit += D(30)  # whatever is left is the new reference
    await broker.run(qs)
    await broker.run(qs)
    assert len(await messages(maker)) == 1  # nothing more told
    async with maker() as s:
        watch = await s.get(CashMovementWatch, link_id)
        assert watch.baseline_gap == D("75.78")
        assert watch.last_outcome == "differenza iniziale non spiegata +75,78 USD"


async def test_a_read_error_keeps_the_pending_reset(maker, qs, broker):
    link_id, _ = await etoro_link(maker)
    await broker.run(qs)
    async with maker() as s:
        watch = await s.get(CashMovementWatch, link_id)
        watch.baseline_gap = None
        watch.last_outcome = "riferimento da rifissare dopo la correzione"
        await s.commit()
    broker.fail = True
    await broker.run(qs)
    broker.fail = False
    broker.fake.etoro["real"].credit += D(30)
    await broker.run(qs)
    texts = [m.text for m in await messages(maker)]
    assert not any("al primo controllo" in t for t in texts)
