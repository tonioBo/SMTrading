"""Fractional quantities of EU instruments on the real eToro account (RIT, 15/12/2026).

eToro declares `unitsQuantityType: fractional` for the EU instruments of the real link,
but the catalog lot of every eu_equity is 1 (Laboratorio, research and backtests use it):
RIT could buy only whole units (2 × XDWH.DE ≈ 123 € instead of the ~150 € wanted). A
portfolio whose broker says the instrument is fractional (the cached tradability) now
trades it in hundredths of a unit; every other portfolio keeps whole units.

The real EtoroLiveAdapter on the in-memory FakeLiveBroker behind the live gate (its `real`
environment, which fills units as given and closes positions in part with
`UnitsToDeduct`): never the network. ENEL.MI at 9.992 EUR, eToro's conversion 1.08472.
"""

import uuid
from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.brokers import tradability as tr
from smtrading.brokers.etoro_core import account_digest
from smtrading.brokers.live.account import account_fingerprint, encrypt_live_config
from smtrading.brokers.live.fake import FakeLiveBroker
from smtrading.brokers.live.gate import make_live_client
from smtrading.brokers.live.reconcile import reconcile_live
from smtrading.brokers.models import BrokerLink
from smtrading.brokers.sync import BrokerSync
from smtrading.brokers.tradable import buyable
from smtrading.common.db import make_engine
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.engine.models import BrokerState, Order, OrderSide, OrderStatus, OrderType
from smtrading.engine.processor import OrderProcessor
from smtrading.engine.quotesource import FakeQuoteSource
from smtrading.engine.service import (
    PlaceOrderRequest,
    close_position,
    place_bracket_order,
    place_oco_order,
    place_order,
    preview_order,
)
from smtrading.events import dispatch_post_commit
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.ledger.models import Account, AccountBalance, AccountKind
from smtrading.portfolios.service import create_portfolio, deposit
from smtrading.positions.models import Position, holds_a_lot
from smtrading.seed import run_seed

D = Decimal
SYM = "ENEL.MI"
CFG = {"api_key": "CANARYETOROAPI0001", "user_key": "CANARYETOROUSER-real-do-not-use"}
OPEN = datetime(2026, 11, 10, 15, 0, tzinfo=UTC)  # Tuesday: Borsa Italiana open
ENEL_ID = 1282  # FakeLiveBroker's eToro id of ENEL.MI
CONV = D("1.08472")
PRICE = D("9.992")
QTY = D("2.43")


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
        if await s.get(Instrument, SYM) is None:
            s.add(Instrument(symbol=SYM, name="Enel", asset_class=AssetClass.eu_equity,
                             market="MTA", currency="EUR", lot_size=D(1),
                             tick_size=D("0.001"), shortable=False))
        await s.commit()
    yield m
    await engine.dispose()


@pytest.fixture
async def redis(redis_url):
    r = Redis.from_url(redis_url)
    await r.flushdb()
    yield r
    await r.aclose()


@pytest.fixture
def fake(monkeypatch):
    f = FakeLiveBroker(price=PRICE)
    f.etoro_conversion[ENEL_ID] = CONV
    monkeypatch.setattr("smtrading.brokers.sync._default_inner", f.transport)
    return f


@pytest.fixture
def qs() -> FakeQuoteSource:
    q = FakeQuoteSource()
    q.set_fx("EUR", "USD", D("1.0848"))
    q.set_quote(SYM, D("9.990"), D("9.994"), PRICE)
    return q


class _Clock:
    def __call__(self) -> datetime:
        return OPEN


async def _rit(maker, redis, *, fractional: bool | None = True, min_usd: str | None = "10"
               ) -> tuple[uuid.UUID, uuid.UUID]:
    """An EUR-base portfolio linked to the real eToro account, its cash in USD; the
    broker's cached answer on ENEL.MI (`fractional` None: no answer cached)."""
    async with maker() as s:
        link = BrokerLink(
            name=f"E-{uuid.uuid4().hex[:8]}", kind="etoro_live", live_state="armed",
            config_encrypted=encrypt_live_config(CFG),
            account_fingerprint=account_fingerprint("etoro_live",
                                                    account_digest(CFG["user_key"])),
            last_account_snapshot={"currency": "USD", "cash_available": "1000"},
            last_snapshot_at=OPEN)
        s.add(link)
        await s.flush()
        p = await create_portfolio(s, name=f"RIT {uuid.uuid4().hex[:6]}",
                                   initial_cash=D(0), base_currency="EUR")
        await deposit(s, p.id, D(300), "USD", author_id="test")
        p.broker_link_id = link.id
        await s.commit()
        pid, link_id = p.id, link.id
    if fractional is not None:
        await tr.write_cached(redis, link_id, {SYM: buyable(
            fractional=fractional, partial_close=True, min_exposure_usd=min_usd)})
    return pid, link_id


def _req(pid, side=OrderSide.buy, qty=QTY, **kw) -> PlaceOrderRequest:
    return PlaceOrderRequest(**{"portfolio_id": pid, "symbol": SYM, "side": side,
                                "type": OrderType.market, "qty": D(qty),
                                "agent_id": "agent-1", **kw})


async def _place(maker, redis, qs, req) -> Order:
    async with maker() as s:
        order = await place_order(s, qs, req, now=OPEN, redis=redis)
        await s.commit()
        await dispatch_post_commit(s, redis)
    return order


async def _settle(maker, redis, qs, n: int = 4) -> None:
    sync = BrokerSync(maker, redis, qs, None, clock=_Clock())
    try:
        for _ in range(n):
            await sync.tick()
    finally:
        await sync.aclose()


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


def _at_etoro(fake) -> Decimal:
    return sum((p["units"] for p in fake.etoro["real"].positions.values()
                if p["instrumentID"] == ENEL_ID), D(0))


async def _bought(maker, redis, qs, fake) -> uuid.UUID:
    pid, _ = await _rit(maker, redis)
    credit0 = fake.etoro["real"].credit
    buy = await _place(maker, redis, qs, _req(pid))
    await _settle(maker, redis, qs)
    o = await _order(maker, buy.id)
    assert (o.status, o.filled_qty) == (OrderStatus.filled, QTY), o.reject_message
    assert await _held(maker, pid) == (QTY, QTY)
    assert _at_etoro(fake) == QTY
    assert credit0 - fake.etoro["real"].credit == QTY * PRICE * CONV  # USD, no fee
    return pid


async def _trigger_stop(maker, redis, qs, fake) -> None:
    fake.price = D("8.9")
    qs.set_quote(SYM, D("8.899"), D("8.901"), D("8.9"))
    assert await OrderProcessor(maker, redis, qs, clock=_Clock()).on_tick(
        SYM, qs._quotes[SYM]) >= 1


# --- the buy --------------------------------------------------------------------------


async def test_rit_buys_hundredths_where_etoro_says_fractional(maker, redis, qs, fake):
    pid = await _bought(maker, redis, qs, fake)
    async with maker() as s:
        assert await s.scalar(select(Position.qty).where(
            Position.portfolio_id == pid, holds_a_lot())) == QTY
    # the reconciliation sees the same 2.43 units on both sides
    async with maker() as s:
        link_id = (await s.get(Order, (await s.scalar(select(Order.id).where(
            Order.portfolio_id == pid))))).broker_link_id
    rec = await reconcile_live(
        maker, link_id, lambda lid: make_live_client(maker, lid, inner=fake.transport()),
        qs=qs)
    assert rec is not None
    assert [d for d in rec.diffs if d.get("symbol") == SYM] == [], rec.diffs


async def test_finer_than_hundredths_is_refused(maker, redis, qs, fake):
    pid, _ = await _rit(maker, redis)
    with pytest.raises(SMTError) as e:
        await _place(maker, redis, qs, _req(pid, qty="2.435"))
    assert e.value.code == ErrorCode.INVALID_ORDER and "0.01" in e.value.message


async def test_whole_units_without_the_brokers_fractional_answer(maker, redis, qs, fake):
    for fractional in (None, False):  # nothing cached, or eToro says whole units
        pid, _ = await _rit(maker, redis, fractional=fractional)
        with pytest.raises(SMTError) as e:
            await _place(maker, redis, qs, _req(pid))
        assert e.value.code == ErrorCode.INVALID_ORDER
        assert "multiple of 1" in e.value.message
        await redis.flushdb()


async def test_a_portfolio_without_broker_keeps_whole_units(maker, redis, qs, fake):
    async with maker() as s:
        p = await create_portfolio(s, name=f"Lab {uuid.uuid4().hex[:6]}",
                                   initial_cash=D(1000), base_currency="EUR")
        await s.commit()
    with pytest.raises(SMTError) as e:
        await _place(maker, redis, qs, _req(p.id))
    assert e.value.code == ErrorCode.INVALID_ORDER and "multiple of 1" in e.value.message
    whole = await _place(maker, redis, qs, _req(p.id, qty="2"))
    assert whole.status != OrderStatus.rejected


async def test_a_fractional_buy_below_the_brokers_minimum_is_refused(maker, redis, qs, fake):
    """eToro's `minPositionExposure` (USD) with a 5 % margin: 0.9 × 9.994 EUR × 1.0848
    ≈ 9.76 USD < 10.5; 1.1 units ≈ 11.93 USD pass. Unknown minimum: 20 USD."""
    pid, _ = await _rit(maker, redis)
    async with maker() as s:
        small = await preview_order(s, qs, _req(pid, qty="0.9"), now=OPEN, redis=redis)
        ok = await preview_order(s, qs, _req(pid, qty="1.1"), now=OPEN, redis=redis)
    assert (small.ok, small.code) == (False, ErrorCode.INVALID_ORDER)
    assert "minimo" in small.message and "10.50 USD" in small.message, small.message
    assert ok.ok, ok.message
    pid2, _ = await _rit(maker, redis, min_usd=None)
    async with maker() as s:
        unknown = await preview_order(s, qs, _req(pid2, qty="1.1"), now=OPEN, redis=redis)
        enough = await preview_order(s, qs, _req(pid2, qty="1.85"), now=OPEN, redis=redis)
    assert unknown.ok is False and "20.00 USD" in unknown.message, unknown.message
    assert enough.ok, enough.message
    async with maker() as s:  # a whole unit is not held to it (as before)
        whole = await preview_order(s, qs, _req(pid2, qty="1"), now=OPEN, redis=redis)
    assert whole.ok, whole.message


# --- the way out ----------------------------------------------------------------------


async def test_buy_fractional_then_a_partial_stop_then_close_the_rest(maker, redis, qs, fake):
    """End to end: 2.43 units bought; a stop and a target on 1.2 of them (an OCO kept by
    SMTrading, eToro takes market orders only); the stop fires: eToro closes 1.2 units of
    the position (`UnitsToDeduct`), 1.23 stay here and there, still a position; then
    close_position sells exactly the 1.23 left."""
    pid = await _bought(maker, redis, qs, fake)
    async with maker() as s:
        target, stop = await place_oco_order(
            s, qs,
            _req(pid, OrderSide.sell, "1.2", type=OrderType.limit, limit_price=D(12),
                 client_order_id="tp"),
            _req(pid, OrderSide.sell, "1.2", type=OrderType.stop, stop_price=D(9),
                 client_order_id="sl"),
            now=OPEN, redis=redis)
        await s.commit()
        await dispatch_post_commit(s, redis)
    assert (target.qty, stop.qty) == (D("1.2"), D("1.2"))
    await _trigger_stop(maker, redis, qs, fake)
    assert (await _order(maker, stop.id)).broker_status == BrokerState.TO_SEND
    await _settle(maker, redis, qs)
    o = await _order(maker, stop.id)
    assert (o.status, o.filled_qty) == (OrderStatus.filled, D("1.2")), o.reject_message
    assert (await _order(maker, target.id)).status == OrderStatus.canceled
    left = QTY - D("1.2")
    assert await _held(maker, pid) == (left, left)
    assert _at_etoro(fake) == left  # one position, closed in part
    assert len(fake.etoro["real"].positions) == 1
    async with maker() as s:
        assert await s.scalar(select(Position.qty).where(
            Position.portfolio_id == pid, holds_a_lot())) == left  # below 1, a position
    async with maker() as s:
        close = await close_position(s, qs, pid, SYM, now=OPEN, redis=redis,
                                     source="admin")
        await s.commit()
        await dispatch_post_commit(s, redis)
    assert close.qty == left
    await _settle(maker, redis, qs)
    o = await _order(maker, close.id)
    assert (o.status, o.filled_qty) == (OrderStatus.filled, left), o.reject_message
    assert await _held(maker, pid) == (0, 0) and _at_etoro(fake) == 0


async def test_a_sell_of_whole_units_leaves_the_fraction(maker, redis, qs, fake):
    """2 of 2.43 sold: 0.43 stay (the catalog lot would have sold all of it)."""
    pid = await _bought(maker, redis, qs, fake)
    sell = await _place(maker, redis, qs, _req(pid, OrderSide.sell, "2"))
    assert sell.qty == D(2)
    await _settle(maker, redis, qs)
    assert (await _order(maker, sell.id)).filled_qty == D(2)
    assert await _held(maker, pid) == (D("0.43"), D("0.43"))
    assert _at_etoro(fake) == D("0.43")


async def test_a_bracket_entry_keeps_its_exits_fractional(maker, redis, qs, fake):
    """The exits of a filled bracket entry are sized to the position (2.43, not the 2 of
    the catalog lot); the stop at its trigger closes all of it at eToro."""
    pid, _ = await _rit(maker, redis)
    async with maker() as s:
        entry, tp, sl = await place_bracket_order(
            s, qs, _req(pid), take_profit=D(12), stop_loss=D(9), now=OPEN, redis=redis)
        await s.commit()
        await dispatch_post_commit(s, redis)
    await _settle(maker, redis, qs)
    assert (await _order(maker, entry.id)).filled_qty == QTY
    assert (await _order(maker, tp.id)).qty == QTY
    assert (await _order(maker, sl.id)).qty == QTY
    await _trigger_stop(maker, redis, qs, fake)
    await _settle(maker, redis, qs)
    o = await _order(maker, sl.id)
    assert (o.status, o.filled_qty) == (OrderStatus.filled, QTY), o.reject_message
    assert await _held(maker, pid) == (0, 0) and _at_etoro(fake) == 0


async def test_etoro_refusing_a_fraction_opens_nothing(maker, redis, qs, fake, monkeypatch):
    """eToro documents no step: if it refused 2.43 units (HTTP 400), the bracket entry is
    rejected with eToro's reason, its exits canceled, nothing held here or there, the
    portfolio still free to trade (a clean refusal, not an unknown outcome)."""
    real_open = fake._etoro_open

    def no_fractions(env, body, ref):
        units = body.get("units")
        if units is not None and D(str(units)) % 1 != 0:
            return httpx.Response(400, json={"errorMessage": "Invalid units precision"})
        return real_open(env, body, ref)

    monkeypatch.setattr(fake, "_etoro_open", no_fractions)
    pid, _ = await _rit(maker, redis)
    async with maker() as s:
        entry, tp, sl = await place_bracket_order(
            s, qs, _req(pid), take_profit=D(12), stop_loss=D(9), now=OPEN, redis=redis)
        await s.commit()
        await dispatch_post_commit(s, redis)
    await _settle(maker, redis, qs)
    o = await _order(maker, entry.id)
    assert o.status == OrderStatus.rejected, (o.status, o.broker_status)
    assert "Invalid units" in (o.reject_message or ""), o.reject_message
    assert (await _order(maker, tp.id)).status == OrderStatus.canceled
    assert (await _order(maker, sl.id)).status == OrderStatus.canceled
    assert await _held(maker, pid) == (0, 0) and _at_etoro(fake) == 0
    whole = await _place(maker, redis, qs, _req(pid, qty="2"))  # not reduce-only
    await _settle(maker, redis, qs)
    assert (await _order(maker, whole.id)).filled_qty == D(2)


async def test_a_position_finer_than_hundredths_is_closed_whole(maker, redis, qs, fake,
                                                                monkeypatch):
    """eToro documents no step and may record more decimals than asked (its own
    positions bought by amount carry them): 2.4299 units held after a 2.43 buy. A close
    of all of it sells all of it, here and at eToro (whole-position close), never 2.42
    with 0.0099 left behind that no order could sell any more."""
    real_open = fake._etoro_open

    def finer(env, body, ref):
        resp = real_open(env, body, ref)
        for pos in env.positions.values():
            if pos["units"] == QTY:
                pos["units"] = D("2.4299")
        for o in env.orders.values():
            for ex in o["positionExecutions"]:
                if ex["openingData"]["units"] == QTY:
                    ex["openingData"]["units"] = D("2.4299")
        return resp

    monkeypatch.setattr(fake, "_etoro_open", finer)
    pid, _ = await _rit(maker, redis)
    buy = await _place(maker, redis, qs, _req(pid))
    await _settle(maker, redis, qs)
    held = D("2.4299")
    assert (await _order(maker, buy.id)).filled_qty == held
    assert await _held(maker, pid) == (held, held) and _at_etoro(fake) == held
    async with maker() as s:
        close = await close_position(s, qs, pid, SYM, now=OPEN, redis=redis,
                                     source="admin")
        await s.commit()
        await dispatch_post_commit(s, redis)
    assert close.qty == held
    await _settle(maker, redis, qs)
    o = await _order(maker, close.id)
    assert (o.status, o.filled_qty) == (OrderStatus.filled, held), o.reject_message
    assert await _held(maker, pid) == (0, 0) and _at_etoro(fake) == 0


# --- revisione indipendente 16/12 ------------------------------------------------------


def _record_units(fake, monkeypatch, recorded: Decimal) -> None:
    """eToro records `recorded` units for a 2.43 buy (no documented step)."""
    real_open = fake._etoro_open

    def finer(env, body, ref):
        resp = real_open(env, body, ref)
        for pos in env.positions.values():
            if pos["units"] == QTY:
                pos["units"] = recorded
        for o in env.orders.values():
            for ex in o["positionExecutions"]:
                if ex["openingData"]["units"] == QTY:
                    ex["openingData"]["units"] = recorded
        return resp

    monkeypatch.setattr(fake, "_etoro_open", finer)


@pytest.mark.parametrize("recorded", [D("2.4299"), D("2.4301")])
async def test_a_bracket_whose_fill_eToro_records_finer_is_protected_and_closed_whole(
        maker, redis, qs, fake, monkeypatch, recorded):
    """A 2.43 bracket entry eToro records as 2.4299 (or 2.4301): the exits never ask
    more than is held, the stop at its trigger closes all of it here and at eToro, no
    short and no residue left behind."""
    _record_units(fake, monkeypatch, recorded)
    pid, _ = await _rit(maker, redis)
    async with maker() as s:
        entry, tp, sl = await place_bracket_order(
            s, qs, _req(pid), take_profit=D(12), stop_loss=D(9), now=OPEN, redis=redis)
        await s.commit()
        await dispatch_post_commit(s, redis)
    await _settle(maker, redis, qs)
    assert (await _order(maker, entry.id)).filled_qty == recorded
    assert await _held(maker, pid) == (recorded, recorded)
    sl_qty = (await _order(maker, sl.id)).qty
    assert abs(recorded - sl_qty) < D("0.01"), sl_qty  # 2.43 on 2.4299: the trigger sells what is held
    await _trigger_stop(maker, redis, qs, fake)
    await _settle(maker, redis, qs)
    o = await _order(maker, sl.id)
    assert o.status == OrderStatus.filled, (o.status, o.broker_status, o.reject_message)
    assert o.filled_qty == recorded
    assert (await _order(maker, tp.id)).status == OrderStatus.canceled
    assert await _held(maker, pid) == (0, 0) and _at_etoro(fake) == 0


async def test_a_sell_beyond_a_fractional_position_is_refused(maker, redis, qs, fake):
    """2.44 of 2.43 held: refused (never a short), nothing sent; 2.43 exactly passes."""
    pid = await _bought(maker, redis, qs, fake)
    with pytest.raises(SMTError) as e:
        await _place(maker, redis, qs, _req(pid, OrderSide.sell, "2.44"))
    assert e.value.code in (ErrorCode.SHORT_NOT_ALLOWED, ErrorCode.INVALID_ORDER)
    assert _at_etoro(fake) == QTY


async def test_a_fractional_sell_with_the_cache_expired(maker, redis, qs, fake):
    """The broker's answer gone from Redis after the buy: a sale of all of 2.43 still
    passes (exact sell); a partial 1.2 is refused (whole units), never sent rounded."""
    pid = await _bought(maker, redis, qs, fake)
    await redis.flushdb()
    with pytest.raises(SMTError) as e:
        await _place(maker, redis, qs, _req(pid, OrderSide.sell, "1.2"))
    assert e.value.code == ErrorCode.INVALID_ORDER
    sell = await _place(maker, redis, qs, _req(pid, OrderSide.sell, "2.43"))
    await _settle(maker, redis, qs)
    o = await _order(maker, sell.id)
    assert (o.status, o.filled_qty) == (OrderStatus.filled, QTY), o.reject_message
    assert await _held(maker, pid) == (0, 0) and _at_etoro(fake) == 0
