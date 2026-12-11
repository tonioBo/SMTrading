"""eToro holds the account's cash in USD (owner decision, 11/12/2026): a fill of an EUR
instrument on an eToro-linked portfolio is settled in USD, at eToro's own conversion of
the fill, so the portfolio's EUR cash nets to zero and only USD moves, as at the broker.

The real EtoroLiveAdapter on the in-memory FakeLiveBroker behind the live gate (its `real`
environment): never the network. ENEL.MI's conversion is the real close of 08/12/2026
(1.08472 USD per EUR)."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.brokers.etoro_core import account_digest
from smtrading.brokers.live.account import account_fingerprint, encrypt_live_config
from smtrading.brokers.live.deposit import BrokerCash, check_live_deposit
from smtrading.brokers.live.fake import FakeLiveBroker
from smtrading.brokers.models import BrokerLink
from smtrading.brokers.sync import BrokerSync
from smtrading.common.db import make_engine
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.engine.models import Order, OrderSide, OrderStatus, OrderType
from smtrading.engine.quotesource import FakeQuoteSource, MemoQuoteSource
from smtrading.engine.service import PlaceOrderRequest, place_order
from smtrading.events import dispatch_post_commit
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.ledger.models import Account, AccountBalance, AccountKind, Journal, JournalType
from smtrading.portfolios.service import create_portfolio, deposit
from smtrading.seed import run_seed

D = Decimal
CFG = {"api_key": "CANARYETOROAPI0001", "user_key": "CANARYETOROUSER-real-do-not-use"}
OPEN = datetime(2026, 11, 10, 15, 0, tzinfo=UTC)  # Tuesday: Borsa Italiana open
ENEL_ID = 1282  # FakeLiveBroker's eToro id of ENEL.MI
CONV = D("1.08472")
PRICE = D("9.992")


@pytest.fixture(autouse=True)
def _env(monkeypatch, pg_url, redis_url):
    monkeypatch.setenv("SMT_DATABASE_URL", pg_url)
    monkeypatch.setenv("SMT_REDIS_URL", redis_url)
    monkeypatch.setenv("SMT_MASTER_KEY", "test-master-key")
    monkeypatch.setenv("SMT_ADMIN_EMAIL", "admin@example.com")
    monkeypatch.setenv("SMT_ADMIN_PASSWORD", "test-password")


@pytest.fixture
async def maker(fresh_db, monkeypatch):
    monkeypatch.setenv("SMT_DATABASE_URL", fresh_db)
    engine = make_engine(fresh_db)
    m = async_sessionmaker(engine, expire_on_commit=False)
    async with m() as s:
        await run_seed(s)
        if await s.get(Instrument, "ENEL.MI") is None:
            s.add(Instrument(symbol="ENEL.MI", name="Enel", asset_class=AssetClass.eu_equity,
                             market="MTA", currency="EUR", lot_size=D(1),
                             tick_size=D("0.001"), shortable=False))
        await s.commit()
    yield m
    await engine.dispose()


@pytest.fixture
async def redis(redis_url):
    r = Redis.from_url(redis_url)
    yield r
    await r.aclose()


@pytest.fixture
def fake(monkeypatch):
    f = FakeLiveBroker(price=PRICE)
    f.etoro_conversion[ENEL_ID] = CONV
    monkeypatch.setattr("smtrading.brokers.sync._default_inner", f.transport)
    return f


def _qs() -> FakeQuoteSource:
    q = FakeQuoteSource()
    q.set_fx("EUR", "USD", D("1.0848"))
    q.set_quote("ENEL.MI", D("9.990"), D("9.994"), PRICE)
    q.set_quote("AAPL", D("99.90"), D("100.00"), D("99.95"))
    return q


class _Clock:
    def __call__(self) -> datetime:
        return OPEN


async def _usd_portfolio(maker, *, usd="100", kind="etoro_live") -> tuple[uuid.UUID, uuid.UUID]:
    """An EUR-base portfolio linked to an eToro account, its cash all in USD."""
    async with maker() as s:
        link = BrokerLink(
            name=f"E-{uuid.uuid4().hex[:8]}", kind=kind, live_state="armed",
            config_encrypted=encrypt_live_config(CFG),
            account_fingerprint=account_fingerprint(kind, account_digest(CFG["user_key"])),
            last_account_snapshot={"currency": "USD", "cash_available": "1000"},
            last_snapshot_at=OPEN)
        s.add(link)
        await s.flush()
        p = await create_portfolio(s, name=f"RIT {uuid.uuid4().hex[:6]}",
                                   initial_cash=D(0), base_currency="EUR")
        await deposit(s, p.id, D(usd), "USD", author_id="test")
        p.broker_link_id = link.id
        await s.commit()
        return p.id, link.id


async def _cash(maker, pid) -> dict[str, Decimal]:
    async with maker() as s:
        rows = await s.execute(
            select(Account.asset, AccountBalance.balance)
            .join(AccountBalance, AccountBalance.account_id == Account.id)
            .where(Account.portfolio_id == pid, Account.kind == AccountKind.cash))
        return {a: b for a, b in rows.all()}


async def _fx_journals(maker, oid) -> list[Journal]:
    async with maker() as s:
        return list(await s.scalars(select(Journal).where(
            Journal.order_id == oid, Journal.type == JournalType.FX).order_by(Journal.seq)))


async def _trade(maker, redis, qs, pid, side, qty, symbol="ENEL.MI") -> Order:
    async with maker() as s:
        order = await place_order(s, qs, PlaceOrderRequest(
            portfolio_id=pid, symbol=symbol, side=side, type=OrderType.market,
            qty=D(qty), agent_id="agent-1"), now=OPEN)
        await s.commit()
        await dispatch_post_commit(s, redis)
        oid = order.id
    sync = BrokerSync(maker, redis, qs, None, clock=_Clock())
    try:
        for _ in range(4):
            await sync.tick()
            async with maker() as s:
                o = await s.get(Order, oid)
            if o.status in (OrderStatus.filled, OrderStatus.rejected, OrderStatus.canceled):
                break
    finally:
        await sync.aclose()
    return o


async def test_buy_and_sell_of_an_eur_instrument_move_only_usd(maker, redis, fake):
    qs = _qs()
    pid, _ = await _usd_portfolio(maker)
    credit0 = fake.etoro["real"].credit

    buy = await _trade(maker, redis, qs, pid, OrderSide.buy, "2")  # funded by USD only
    assert buy.status == OrderStatus.filled, buy.reject_message
    debit = credit0 - fake.etoro["real"].credit  # 2 × 9.992 × 1.08472 = 21.6775…
    cash = await _cash(maker, pid)
    assert cash.get("EUR", D(0)) == 0
    assert cash["USD"] == D(100) - debit.quantize(D("0.01"))
    [fx] = await _fx_journals(maker, buy.id)
    assert "cambio del broker" in fx.reason and "1.08472" in fx.reason

    sell = await _trade(maker, redis, qs, pid, OrderSide.sell, "2")
    assert sell.status == OrderStatus.filled, sell.reject_message
    cash = await _cash(maker, pid)
    assert cash.get("EUR", D(0)) == 0
    assert cash["USD"] == D("100.00")  # the same rate back, no fee
    [fx] = await _fx_journals(maker, sell.id)
    assert "1.08472" in fx.reason


async def test_without_the_broker_rate_the_current_one_is_used_and_said(maker, redis, fake):
    fake.etoro_report_open_conversion = False
    qs = _qs()
    pid, _ = await _usd_portfolio(maker)
    buy = await _trade(maker, redis, qs, pid, OrderSide.buy, "2")
    assert buy.status == OrderStatus.filled, buy.reject_message
    cash = await _cash(maker, pid)
    assert cash.get("EUR", D(0)) == 0
    assert cash["USD"] == D(100) - (2 * PRICE * D("1.0848")).quantize(D("0.01"))
    [fx] = await _fx_journals(maker, buy.id)
    assert "tasso corrente" in fx.reason


async def test_a_usd_instrument_on_etoro_has_no_conversion(maker, redis, fake):
    fake.price = D(100)
    qs = _qs()
    pid, _ = await _usd_portfolio(maker, usd="500")
    buy = await _trade(maker, redis, qs, pid, OrderSide.buy, "1", symbol="AAPL")
    assert buy.status == OrderStatus.filled, buy.reject_message
    assert await _fx_journals(maker, buy.id) == []
    assert (await _cash(maker, pid))["USD"] == D(400)


async def test_deposit_guard_accepts_a_usd_deposit_that_fits_exactly(maker):
    pid, link_id = await _usd_portfolio(maker, usd="100")
    memo = MemoQuoteSource(_qs())
    memo.freeze()
    broker = BrokerCash(link_id, D("146.82"), "USD", memo)
    async with maker() as s:
        from smtrading.portfolios.models import Portfolio

        p = await s.get(Portfolio, pid)
        await check_live_deposit(s, p, broker, D("46.82"), "USD")  # exactly what is there
        with pytest.raises(SMTError) as e:
            await check_live_deposit(s, p, broker, D("46.83"), "USD")
        assert e.value.code == ErrorCode.INVALID_ORDER


# --- the one-off conversion of the cash booked before (CLI etoro-cash-to-usd) ------------


async def _cli(maker, *argv) -> tuple[int, dict]:
    import json

    from smtrading.cli import build_parser, run_command

    code, out = await run_command(build_parser().parse_args(list(argv)), maker, _qs(), None)
    return code, json.loads(out)


async def test_cli_converts_the_eur_cash_once_dry_run_first(maker):
    pid, _ = await _usd_portfolio(maker, usd="150")
    async with maker() as s:
        await deposit(s, pid, D("500"), "EUR", author_id="test")
        await s.commit()
    args = ("etoro-cash-to-usd", "--portfolio", str(pid), "--currency", "EUR",
            "--rate", "1,0850", "--reason", "come eToro")
    code, out = await _cli(maker, *args)
    assert code == 0 and out["applied"] is False
    assert (D(out["amount"]), D(out["usd"])) == (D(500), D("542.50"))
    assert D(out["after"]["USD"]) == D("692.50")
    assert await _cash(maker, pid) == {"USD": D(150), "EUR": D(500)}  # nothing written

    code, out = await _cli(maker, *args, "--apply")
    assert code == 0 and out["applied"] is True
    cash = await _cash(maker, pid)
    assert (cash["USD"], cash["EUR"]) == (D("692.50"), D(0))
    async with maker() as s:
        j = await s.get(Journal, uuid.UUID(out["journal_ids"][0]))
        assert j.type == JournalType.FX and "come eToro" in j.reason

    code, out = await _cli(maker, *args, "--apply")  # again: nothing to do
    assert code == 0 and out["applied"] is False and D(out["amount"]) == 0
    assert (await _cash(maker, pid))["USD"] == D("692.50")


async def test_cli_refuses_a_portfolio_not_on_etoro(maker):
    async with maker() as s:
        p = await create_portfolio(s, name=f"Paper {uuid.uuid4().hex[:6]}",
                                   initial_cash=D(100))
        await s.commit()
    code, out = await _cli(maker, "etoro-cash-to-usd", "--portfolio", str(p.id),
                           "--currency", "EUR", "--rate", "1.17", "--reason", "x", "--apply")
    assert code == 1 and out["error"]["code"] == "INVALID_ORDER"
    assert await _cash(maker, p.id) == {"EUR": D(100)}


async def test_a_buy_short_of_usd_by_a_cent_borrows_usd_never_eur(maker, redis, fake,
                                                                  monkeypatch):
    """eToro debits a cent more than our ledger holds: the settlement still converts from
    USD, the cent becomes a USD loan; no EUR loan for the whole notional."""
    from smtrading.engine.execution import AccountSettlement

    async def settlement(self, session, order, bo):
        return AccountSettlement("USD", CONV, True, D("30.01"))

    monkeypatch.setattr(BrokerSync, "_settlement", settlement)
    qs = _qs()
    pid, _ = await _usd_portfolio(maker, usd="30")
    buy = await _trade(maker, redis, qs, pid, OrderSide.buy, "2")
    assert buy.status == OrderStatus.filled, buy.reject_message
    async with maker() as s:
        rows = dict((await s.execute(
            select(Account.kind, AccountBalance.balance)
            .join(AccountBalance, AccountBalance.account_id == Account.id)
            .where(Account.portfolio_id == pid, Account.asset == "EUR",
                   Account.kind.in_((AccountKind.cash, AccountKind.margin_loan))))).all())
        loan_usd = await s.scalar(
            select(AccountBalance.balance)
            .join(Account, Account.id == AccountBalance.account_id)
            .where(Account.portfolio_id == pid, Account.asset == "USD",
                   Account.kind == AccountKind.margin_loan))
    assert rows.get(AccountKind.margin_loan, D(0)) == 0
    assert rows.get(AccountKind.cash, D(0)) == 0
    assert loan_usd == D("-0.01")
    assert (await _cash(maker, pid)).get("USD", D(0)) == 0


async def _set_broker_cash(maker, link_id, cash) -> None:
    async with maker() as s:
        link = await s.get(BrokerLink, link_id)
        link.last_account_snapshot = {**link.last_account_snapshot, "cash_available": str(cash)}
        await s.commit()


async def test_cli_refuses_an_implausible_rate_unless_forced(maker):
    pid, link_id = await _usd_portfolio(maker, usd="150")
    async with maker() as s:
        await deposit(s, pid, D("100"), "EUR", author_id="test")
        await s.commit()
    await _set_broker_cash(maker, link_id, "260.00")
    args = ("etoro-cash-to-usd", "--portfolio", str(pid), "--currency", "EUR",
            "--reason", "x")
    code, out = await _cli(maker, *args, "--rate", "1.20")  # 10.6 % from 1.0848
    assert code == 1 and out["error"]["details"]["field"] == "rate"
    code, out = await _cli(maker, *args, "--rate", "1.20", "--force")
    assert code == 0 and out["applied"] is False


async def test_cli_dry_run_shows_the_gap_with_the_broker_and_apply_resets_the_watch(maker):
    from smtrading.brokers.live.models import CashMovementWatch

    pid, link_id = await _usd_portfolio(maker, usd="150")
    async with maker() as s:
        await deposit(s, pid, D("265.25"), "EUR", author_id="test")
        s.add(CashMovementWatch(link_id=link_id, baseline_gap=D("45.78"),
                                last_outcome="differenza iniziale non spiegata +45,78 USD"))
        await s.commit()
    await _set_broker_cash(maker, link_id, "482.78")
    args = ("etoro-cash-to-usd", "--portfolio", str(pid), "--currency", "EUR",
            "--rate", "1.0848", "--reason", "deposito iniziale come eToro",
            "--correction", "45.04")
    code, out = await _cli(maker, *args)
    assert code == 0 and out["applied"] is False
    # 265.25 EUR × 1.0848 = 287.74; 150 + 287.74 + 45.04 = 482.78 = eToro's cash
    assert D(out["usd"]) == D("287.74")
    assert D(out["broker_cash"]) == D("482.78")
    assert D(out["our_cash_after"]) == D("482.78")
    assert D(out["gap_after"]) == D(0)
    assert await _cash(maker, pid) == {"USD": D(150), "EUR": D("265.25")}

    code, out = await _cli(maker, *args, "--apply")
    assert code == 0 and out["applied"] is True
    assert await _cash(maker, pid) == {"USD": D("482.78"), "EUR": D(0)}
    async with maker() as s:
        types = [j.type for j in await s.scalars(
            select(Journal).where(Journal.reason.contains("deposito iniziale")))]
        assert sorted(types) == sorted([JournalType.FX, JournalType.DEPOSIT])
        watch = await s.get(CashMovementWatch, link_id)
        assert watch.baseline_gap is None and watch.pending_gap is None
        assert watch.last_outcome == "riferimento da rifissare dopo la correzione"


async def test_cli_refuses_to_apply_more_cash_than_the_broker_holds(maker):
    pid, link_id = await _usd_portfolio(maker, usd="150")
    async with maker() as s:
        await deposit(s, pid, D("265.25"), "EUR", author_id="test")
        await s.commit()
    await _set_broker_cash(maker, link_id, "482.78")
    args = ("etoro-cash-to-usd", "--portfolio", str(pid), "--currency", "EUR",
            "--rate", "1.0848", "--reason", "x", "--correction", "60")
    code, out = await _cli(maker, *args)  # the dry run shows it
    assert code == 0 and D(out["gap_after"]) == D("-14.96")
    code, out = await _cli(maker, *args, "--apply")
    assert code == 1 and out["error"]["details"]["field"] == "correction"
    assert await _cash(maker, pid) == {"USD": D(150), "EUR": D("265.25")}
