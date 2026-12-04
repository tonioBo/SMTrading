"""Alpaca equities finer than the lot: no residue left behind (04/12, REA, real money).

The first real order: SPY bought for an amount, filled 0.020401497 @ 734.75 (Alpaca
fills fractional shares to 9 decimals); the sell of 0.020401497 was floored to the
0.000001 lot (0.020401) and filled, leaving 0.000000497 SPY here and at Alpaca, which
then raised «Posizione senza protezione».

The real AlpacaPaperAdapter (same protocol as the real one) on the FakeLiveBroker
transport, which fills an amount to 9 decimals as Alpaca does: 14.99 $ at 734.75 is
0.020401497 shares. Every way out sells the exact position: a sell of exactly what is
held, a sell that would leave less than one lot, close_position, an OCO stop at its
trigger, and an order sized to the lot by anything else (BrokerSync at the send). A
residue already there is no open position for the checks, and close_position sells it.
"""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import httpx
import pytest
from redis.asyncio import Redis
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.brokers.live.fake import FakeLiveBroker
from smtrading.brokers.service import create_link, link_portfolio
from smtrading.brokers.sync import BrokerSync
from smtrading.common.db import make_engine
from smtrading.engine.models import (
    BrokerState,
    Order,
    OrderSide,
    OrderStatus,
    OrderType,
    TimeInForce,
)
from smtrading.engine.processor import OrderProcessor
from smtrading.engine.quotesource import FakeQuoteSource
from smtrading.engine.service import (
    PlaceOrderRequest,
    close_position,
    place_oco_order,
    place_order,
)
from smtrading.events import dispatch_post_commit
from smtrading.instruments.models import Instrument
from smtrading.instruments.service import exact_held, floor_to_lot, whole_sell
from smtrading.ledger.models import Account, AccountBalance, AccountKind
from smtrading.portfolios.service import create_portfolio
from smtrading.positions.models import Position, holds_a_lot
from smtrading.positions.protection import find_problems
from smtrading.seed import run_seed

D = Decimal
SYM = "SPY"
NOW = datetime(2026, 12, 4, 14, 37, tzinfo=UTC)  # Friday 09:37 in New York
PRICE = D("734.75")
AMOUNT = D("14.99")
FILLED = D("0.020401497")  # what Alpaca filled (9 decimals)
FLOORED = D("0.020401")  # FILLED floored to the 0.000001 lot: what was sold on 04/12
DUST = D("0.000000497")  # what that left behind
LOT, STEP = D("0.000001"), D("0.000000001")
CFG = {"key_id": "KID-CANARY-0001", "secret_key": "SEC-CANARY-0002"}


def test_the_exact_quantities():
    assert floor_to_lot(FILLED, LOT) == FLOORED and FILLED - FLOORED == DUST
    assert whole_sell(FLOORED, FILLED, LOT, STEP) == FILLED  # less than a lot left: all
    assert whole_sell(D("0.0204"), FILLED, LOT, STEP) == D("0.0204")  # a lot or more left
    assert whole_sell(FLOORED, FILLED, LOT, None) == FLOORED  # broker without a finer step
    assert exact_held(FILLED, LOT, STEP) == FILLED
    assert exact_held(FILLED, LOT, None) == FLOORED
    assert exact_held(D("0.0000000005"), LOT, STEP) == 0  # finer than the broker: floored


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
async def redis(redis_url):
    r = Redis.from_url(redis_url)
    await r.flushdb()
    yield r
    await r.aclose()


@pytest.fixture
def qs():
    q = FakeQuoteSource()
    q.set_fx("EUR", "USD", D("1.25"))
    q.set_quote(SYM, PRICE - D("0.01"), PRICE, PRICE)
    return q


@pytest.fixture
async def alpaca():
    fake = FakeLiveBroker(price=PRICE)
    fake.alpaca.cash = D(105)
    async with httpx.AsyncClient(transport=fake.transport()) as http:
        yield fake, http


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


async def _portfolio(maker) -> uuid.UUID:
    async with maker() as s:
        p = await create_portfolio(s, name=f"REA-{uuid.uuid4().hex[:8]}",
                                   initial_cash=D(100), base_currency="USD", leverage=D(1))
        link = await create_link(s, f"L-{uuid.uuid4().hex[:8]}", "alpaca_paper", dict(CFG))
        await link_portfolio(s, p.id, link.id)
        await s.commit()
        return p.id


def _req(pid, **kw) -> PlaceOrderRequest:
    return PlaceOrderRequest(**{"portfolio_id": pid, "symbol": SYM, "side": OrderSide.sell,
                                "type": OrderType.market, "qty": FILLED, **kw})


async def _order(maker, oid) -> Order:
    async with maker() as s:
        return await s.get(Order, oid)


async def _held(maker, pid) -> tuple[Decimal, Decimal]:
    async with maker() as s:
        ledger = await s.scalar(
            select(AccountBalance.balance)
            .join(Account, AccountBalance.account_id == Account.id)
            .where(Account.portfolio_id == pid, Account.asset == SYM,
                   Account.kind == AccountKind.position)) or D(0)
        row = await s.scalar(select(Position.qty).where(
            Position.portfolio_id == pid, Position.symbol == SYM)) or D(0)
        return ledger, row


async def _settle(maker, redis, qs, http, n: int = 3) -> None:
    sync = BrokerSync(maker, redis, qs, http, clock=Clock(NOW))
    for _ in range(n):
        await sync.tick()


async def _place(maker, redis, qs, req) -> Order:
    async with maker() as s:
        order = await place_order(s, qs, req, now=NOW)
        await s.commit()
        await dispatch_post_commit(s, redis)
    return order


async def _bought(maker, redis, qs, alpaca) -> uuid.UUID:
    """14.99 $ of SPY by amount: 0.020401497 here and at Alpaca."""
    fake, http = alpaca
    pid = await _portfolio(maker)
    buy = await _place(maker, redis, qs, _req(pid, side=OrderSide.buy, qty=None,
                                              notional=AMOUNT, tif=TimeInForce.day))
    await _settle(maker, redis, qs, http)
    assert (await _order(maker, buy.id)).status == OrderStatus.filled
    assert await _held(maker, pid) == (FILLED, FILLED)
    assert fake.alpaca.positions[SYM] == FILLED
    return pid


async def _flat(maker, pid, fake, order_id) -> None:
    o = await _order(maker, order_id)
    assert (o.status, o.filled_qty) == (OrderStatus.filled, FILLED)
    assert fake.alpaca.orders[o.broker_order_id]["qty"] == "0.020401497"
    assert await _held(maker, pid) == (0, 0)
    assert SYM not in fake.alpaca.positions  # nothing left at Alpaca either


async def test_a_sell_of_the_exact_position_is_sent_exact(maker, redis, qs, alpaca):
    """04/12: the owner sold the filled quantity; it was floored to 0.020401."""
    fake, http = alpaca
    pid = await _bought(maker, redis, qs, alpaca)
    sell = await _place(maker, redis, qs, _req(pid))
    assert (sell.qty, sell.status) == (FILLED, OrderStatus.pending)
    await _settle(maker, redis, qs, http)
    await _flat(maker, pid, fake, sell.id)


async def test_a_sell_leaving_less_than_one_lot_sells_all(maker, redis, qs, alpaca):
    """An agent selling the lot-floored quantity (0.020401): all of it goes."""
    fake, http = alpaca
    pid = await _bought(maker, redis, qs, alpaca)
    sell = await _place(maker, redis, qs, _req(pid, qty=FLOORED))
    assert sell.qty == FILLED
    await _settle(maker, redis, qs, http)
    await _flat(maker, pid, fake, sell.id)
    # a sell leaving a lot or more keeps its quantity
    pid = await _bought(maker, redis, qs, alpaca)
    part = await _place(maker, redis, qs, _req(pid, qty=D("0.0204")))
    assert part.qty == D("0.0204")


async def test_close_position_sells_the_exact_position(maker, redis, qs, alpaca):
    fake, http = alpaca
    pid = await _bought(maker, redis, qs, alpaca)
    async with maker() as s:
        close = await close_position(s, qs, pid, SYM, now=NOW)
        await s.commit()
        await dispatch_post_commit(s, redis)
    assert close.qty == FILLED and close.reduce_only
    await _settle(maker, redis, qs, http)
    await _flat(maker, pid, fake, close.id)


async def test_an_oco_stop_at_its_trigger_sells_the_exact_position(
        maker, redis, qs, alpaca):
    """Protective exits (kept by SMTrading on Alpaca, sent at market at the trigger)
    sized to the lot-floored quantity: the position goes whole."""
    fake, http = alpaca
    pid = await _bought(maker, redis, qs, alpaca)
    async with maker() as s:
        tp, sl = await place_oco_order(
            s, qs, _req(pid, qty=FLOORED, type=OrderType.limit, limit_price=D(800),
                        client_order_id="tp"),
            _req(pid, qty=FLOORED, type=OrderType.stop, stop_price=D(700),
                 client_order_id="sl"), now=NOW)
        await s.commit()
        await dispatch_post_commit(s, redis)
    assert (tp.qty, sl.qty) == (FILLED, FILLED)
    fake.price = D(699)
    qs.set_quote(SYM, D(699), D("699.01"), D(699))
    assert await OrderProcessor(maker, redis, qs, clock=Clock(NOW)).on_tick(
        SYM, qs._quotes[SYM]) == 1
    assert (await _order(maker, sl.id)).broker_status == BrokerState.TO_SEND
    await _settle(maker, redis, qs, http)
    o = await _order(maker, sl.id)
    assert (o.status, o.filled_qty) == (OrderStatus.filled, FILLED)
    assert await _held(maker, pid) == (0, 0) and SYM not in fake.alpaca.positions
    assert (await _order(maker, tp.id)).status == OrderStatus.canceled


async def test_a_lot_sized_sell_is_sized_to_the_position_at_the_send(
        maker, redis, qs, alpaca):
    """Any sell that reaches BrokerSync sized to the lot (a rule, a plan or day close, a
    bracket exit sized from the fill) leaves no residue: sized at the send."""
    fake, http = alpaca
    pid = await _bought(maker, redis, qs, alpaca)
    async with maker() as s:
        link_id = (await s.scalar(select(Order.broker_link_id).where(
            Order.portfolio_id == pid)))
        o = Order(portfolio_id=pid, symbol=SYM, side=OrderSide.sell, type=OrderType.market,
                  qty=FLOORED, reduce_only=True, status=OrderStatus.pending,
                  broker_link_id=link_id, broker_status=BrokerState.TO_SEND,
                  source="system")
        s.add(o)
        await s.commit()
    await _settle(maker, redis, qs, http)
    await _flat(maker, pid, fake, o.id)


async def _dust(maker, redis, qs, alpaca) -> uuid.UUID:
    """REA as it is: 0.000000497 SPY left here and at Alpaca by the sell of 0.020401
    (made with the lot set to 1e-9 for a moment: the old behaviour)."""
    fake, http = alpaca
    pid = await _bought(maker, redis, qs, alpaca)
    async with maker() as s:
        await s.execute(update(Instrument).where(Instrument.symbol == SYM)
                        .values(lot_size=STEP))
        await s.commit()
    try:
        with pytest.MonkeyPatch.context() as mp:  # no whole-position sizing: the old code
            mp.setattr("smtrading.brokers.alpaca_core._AlpacaProtocol.exact_position_step",
                       classmethod(lambda cls, i: None))
            sell = await _place(maker, redis, qs, _req(pid, qty=FLOORED))
            await _settle(maker, redis, qs, http)
    finally:
        async with maker() as s:
            await s.execute(update(Instrument).where(Instrument.symbol == SYM)
                            .values(lot_size=LOT))
            await s.commit()
    assert (await _order(maker, sell.id)).filled_qty == FLOORED
    assert await _held(maker, pid) == (DUST, DUST)
    assert fake.alpaca.positions[SYM] == DUST
    return pid


async def test_a_residue_is_no_open_position_and_close_position_clears_it(
        maker, redis, qs, alpaca):
    fake, http = alpaca
    pid = await _dust(maker, redis, qs, alpaca)
    later = datetime.now(UTC) + timedelta(hours=2)  # past the protection check's grace
    async with maker() as s:
        findings, _ = await find_problems(s, later, ZoneInfo("Europe/Rome"))
        assert [f for f in findings if f.position.portfolio_id == pid] == []
        assert await s.scalar(select(Position.qty).where(
            Position.portfolio_id == pid, holds_a_lot())) is None
        assert await s.scalar(select(Position.qty).where(
            Position.portfolio_id == pid, Position.qty != 0)) == DUST  # still in the ledger
    async with maker() as s:
        close = await close_position(s, qs, pid, SYM, now=NOW, source="admin")
        await s.commit()
        await dispatch_post_commit(s, redis)
    assert close.qty == DUST and close.status != OrderStatus.rejected
    await _settle(maker, redis, qs, http)
    o = await _order(maker, close.id)
    assert (o.status, o.filled_qty) == (OrderStatus.filled, DUST)
    assert fake.alpaca.orders[o.broker_order_id]["qty"] == "0.000000497"
    assert await _held(maker, pid) == (0, 0) and SYM not in fake.alpaca.positions


async def test_a_position_of_a_lot_or_more_without_a_stop_still_alerts(
        maker, redis, qs, alpaca):
    pid = await _bought(maker, redis, qs, alpaca)
    async with maker() as s:
        findings, _ = await find_problems(s, datetime.now(UTC) + timedelta(hours=2),
                                          ZoneInfo("Europe/Rome"))
    assert [f.position.symbol for f in findings if f.position.portfolio_id == pid] == [SYM]
