"""K1 (Matteo 15/12): a synthetic stop of a real portfolio (REA, RIT: kept by SMTrading,
sent at market when its trigger is reached) that fires while the kill switch is on
(`cancel_open=False`), the portfolio is locked, the link is not armed or disabled, or the
send is refused before reaching the broker, is NOT sent and does NOT die: it stays
watched (`pending`), a critical Telegram alert «stop scattato ma bloccato» goes out at
once (once per order), and it fires normally once the block is lifted.

A real-money link without keys (nothing can reach a broker: the respx mock refuses any
request) and a position bought on the simulator before linking, as in test_live_sync.
"""

import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest
import respx
from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.activity.models import Activity, ActivityLevel
from smtrading.brokers.live.alpaca_live import AlpacaLiveAdapter
from smtrading.brokers.models import BrokerLink
from smtrading.brokers.sync import BrokerSync
from smtrading.common.db import make_engine
from smtrading.common.errors import ErrorCode
from smtrading.engine.models import BrokerState, Order, OrderSide, OrderStatus, OrderType
from smtrading.engine.processor import OrderProcessor
from smtrading.engine.quotesource import FakeQuoteSource
from smtrading.engine.service import PlaceOrderRequest, place_order
from smtrading.events import dispatch_post_commit
from smtrading.portfolios.models import Portfolio, PortfolioStatus
from smtrading.portfolios.service import create_portfolio
from smtrading.risk.settings import set_kill_switch
from smtrading.seed import run_seed

D = Decimal
OPEN = datetime(2026, 11, 10, 15, 0, tzinfo=UTC)  # Tuesday: NASDAQ open
STOP = D("95.00")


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
    q.set_fx("USD", "EUR", D("0.8"))
    q.set_quote("AAPL", D("99.90"), D("100.00"), D("99.95"))
    return q


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def _no_broker():
    """Any request to a broker fails the test (nothing may be sent)."""
    return respx.mock(assert_all_mocked=True, assert_all_called=False)


TEN = D(10)


async def _real_portfolio_holding(maker, redis, qs, qty=TEN) -> tuple[uuid.UUID, uuid.UUID]:
    """A portfolio on an armed real-money link holding `qty` AAPL (bought on the simulator
    before linking: no keys, nothing real)."""
    async with maker() as s:
        p = await create_portfolio(s, name=f"P-{uuid.uuid4().hex[:8]}",
                                   initial_cash=D(10000))
        link = BrokerLink(name=f"L-{uuid.uuid4().hex[:8]}", kind="alpaca_live",
                          live_state="armed",
                          last_account_snapshot={"currency": "USD", "cash_available": "100000"},
                          last_snapshot_at=OPEN)
        s.add(link)
        await s.flush()
        pid, link_id = p.id, link.id
        await place_order(s, qs, PlaceOrderRequest(
            portfolio_id=pid, symbol="AAPL", side=OrderSide.buy, type=OrderType.market,
            qty=qty), now=OPEN)
        p.broker_link_id = link_id
        await s.commit()
        await dispatch_post_commit(s, redis)
    return pid, link_id


async def _synthetic(maker, pid, *, side=OrderSide.sell, qty=TEN, type_=OrderType.stop,
                     reduce_only=True) -> uuid.UUID:
    """A synthetic stop watched by SMTrading (as the REA/RIT exits are)."""
    async with maker() as s:
        o = Order(portfolio_id=pid, symbol="AAPL", side=side, type=type_, qty=qty,
                  stop_price=STOP, status=OrderStatus.pending, synthetic=True,
                  reduce_only=reduce_only, source="agent", agent_id="agent-1")
        s.add(o)
        await s.commit()
        return o.id


async def _tick(maker, redis, qs, bid: str, ask: str, last: str | None = None) -> int:
    qs.set_quote("AAPL", D(bid), D(ask), D(last) if last else None, ts=OPEN)
    return await OrderProcessor(maker, redis, qs, clock=Clock(OPEN)).on_tick(
        "AAPL", qs._quotes["AAPL"])


async def _sync_tick(maker, redis, qs) -> None:
    with _no_broker():
        await BrokerSync(maker, redis, qs, None, clock=Clock(OPEN)).tick()


async def _order(maker, oid) -> Order:
    async with maker() as s:
        return await s.get(Order, oid)


async def _alerts(maker, oid) -> list[Activity]:
    async with maker() as s:
        return list(await s.scalars(
            select(Activity).where(Activity.type == "live.stop_blocked",
                                   Activity.data["order_id"].astext == str(oid))))


async def _kill(maker, on: bool) -> None:
    async with maker() as s:
        await set_kill_switch(s, on)
        await s.commit()


async def _status(maker, pid, status: PortfolioStatus) -> None:
    async with maker() as s:
        (await s.get(Portfolio, pid)).status = status
        await s.commit()


def _watched(o: Order) -> bool:
    return (o.status == OrderStatus.pending and o.broker_link_id is None
            and o.broker_status is None and o.reject_code is None)


async def test_kill_switch_holds_a_fired_real_stop_alerts_once_and_resumes(maker, redis, qs):
    pid, link_id = await _real_portfolio_holding(maker, redis, qs)
    oid = await _synthetic(maker, pid)
    await _kill(maker, True)  # cancel_open=False: the stop stays open
    await _tick(maker, redis, qs, "94.00", "94.10", "94.05")  # through the stop
    await _sync_tick(maker, redis, qs)
    o = await _order(maker, oid)
    assert _watched(o), (o.status, o.broker_status, o.reject_code)
    (alert,) = await _alerts(maker, oid)
    assert alert.level == ActivityLevel.critical and alert.telegram == "pending"
    assert "stop" in alert.summary.lower() and "kill switch" in alert.summary
    assert "bloccato" in alert.summary
    assert alert.portfolio_id == pid
    # still through the stop, more passes: no second alert, never rejected
    for _ in range(3):
        await _tick(maker, redis, qs, "93.00", "93.10", "93.05")
        await _sync_tick(maker, redis, qs)
    assert _watched(await _order(maker, oid))
    assert len(await _alerts(maker, oid)) == 1
    # the switch is turned off: the stop fires normally (handed to BrokerSync at market)
    await _kill(maker, False)
    await _tick(maker, redis, qs, "93.00", "93.10", "93.05")
    o = await _order(maker, oid)
    assert o.status == OrderStatus.triggered
    assert o.broker_link_id == link_id and o.broker_status == BrokerState.TO_SEND


async def test_kill_switch_holds_a_stop_that_has_not_fired_without_alerting(maker, redis, qs):
    """No alert while the price is above the stop: the switch alone changes nothing."""
    pid, _ = await _real_portfolio_holding(maker, redis, qs)
    oid = await _synthetic(maker, pid)
    await _kill(maker, True)
    await _tick(maker, redis, qs, "99.00", "99.10", "99.05")
    assert _watched(await _order(maker, oid))
    assert await _alerts(maker, oid) == []


async def test_locked_portfolio_holds_a_fired_real_stop(maker, redis, qs):
    pid, _ = await _real_portfolio_holding(maker, redis, qs)
    oid = await _synthetic(maker, pid)
    await _status(maker, pid, PortfolioStatus.locked)
    await _tick(maker, redis, qs, "94.00", "94.10", "94.05")
    await _sync_tick(maker, redis, qs)
    o = await _order(maker, oid)
    assert _watched(o), (o.status, o.reject_code)
    (alert,) = await _alerts(maker, oid)
    assert "blocc" in alert.summary and "portafoglio" in alert.summary
    await _status(maker, pid, PortfolioStatus.active)
    await _tick(maker, redis, qs, "94.00", "94.10", "94.05")
    o = await _order(maker, oid)
    assert o.status == OrderStatus.triggered and o.broker_status == BrokerState.TO_SEND


async def test_a_link_not_armed_holds_a_fired_real_stop(maker, redis, qs):
    pid, link_id = await _real_portfolio_holding(maker, redis, qs)
    oid = await _synthetic(maker, pid)
    async with maker() as s:
        (await s.get(BrokerLink, link_id)).live_state = "configured"
        await s.commit()
    await _tick(maker, redis, qs, "94.00", "94.10", "94.05")
    await _sync_tick(maker, redis, qs)
    assert _watched(await _order(maker, oid))
    assert len(await _alerts(maker, oid)) == 1


async def test_kill_switch_turned_on_after_the_trigger_puts_the_stop_back(maker, redis, qs):
    """The stop fired with the switch off (handed to BrokerSync); the switch is turned on
    before BrokerSync sends it: back to watching (never rejected), alerted, and it fires
    again once the switch is off."""
    pid, link_id = await _real_portfolio_holding(maker, redis, qs)
    oid = await _synthetic(maker, pid)
    await _tick(maker, redis, qs, "94.00", "94.10", "94.05")
    o = await _order(maker, oid)
    assert o.status == OrderStatus.triggered and o.broker_status == BrokerState.TO_SEND
    await _kill(maker, True)
    await _sync_tick(maker, redis, qs)
    o = await _order(maker, oid)
    assert _watched(o), (o.status, o.broker_status, o.reject_code)
    assert len(await _alerts(maker, oid)) == 1
    await _kill(maker, False)
    await _tick(maker, redis, qs, "94.00", "94.10", "94.05")
    o = await _order(maker, oid)
    assert o.status == OrderStatus.triggered and o.broker_link_id == link_id
    assert o.broker_status == BrokerState.TO_SEND


@pytest.mark.parametrize("change", ["kill_switch", "disarmed", "locked"])
async def test_gate_closed_on_a_fired_real_stop_puts_it_back(maker, redis, qs, monkeypatch,
                                                             change):
    """The state changes after BrokerSync's own checks (in `prepare`): the gate refuses the
    POST. A fired synthetic stop goes back to watching instead of being rejected."""
    pid, link_id = await _real_portfolio_holding(maker, redis, qs)
    oid = await _synthetic(maker, pid)
    await _tick(maker, redis, qs, "94.00", "94.10", "94.05")

    async def flip(self, instruments=()):
        async with maker() as s:
            if change == "kill_switch":
                await set_kill_switch(s, True)
            elif change == "disarmed":
                (await s.get(BrokerLink, link_id)).live_state = "configured"
            else:
                (await s.get(Portfolio, pid)).status = PortfolioStatus.locked
            await s.commit()

    monkeypatch.setattr(AlpacaLiveAdapter, "prepare", flip)
    await _sync_tick(maker, redis, qs)
    o = await _order(maker, oid)
    assert _watched(o), (o.status, o.broker_status, o.reject_code)
    assert o.broker_sent_at is None
    assert len(await _alerts(maker, oid)) == 1


async def test_an_opening_stop_is_still_refused_by_the_kill_switch(maker, redis, qs):
    """Only a stop that reduces a real position waits: a buy stop that adds to the long
    position is refused by the kill switch as before, with no stop alert."""
    pid, _ = await _real_portfolio_holding(maker, redis, qs)
    oid = await _synthetic(maker, pid, side=OrderSide.buy, qty=D(5), reduce_only=False)
    async with maker() as s:
        (await s.get(Order, oid)).stop_price = D("101.00")
        await s.commit()
    await _kill(maker, True)
    await _tick(maker, redis, qs, "101.50", "101.60", "101.55")
    o = await _order(maker, oid)
    assert o.status == OrderStatus.rejected and o.reject_code == ErrorCode.KILL_SWITCH_ACTIVE
    assert await _alerts(maker, oid) == []


async def test_the_alert_reaches_telegram_as_a_real_money_alert(maker, redis, qs):
    """The `live.stop_blocked` row is rendered as a «🔴 REALE» alert (sent at once)."""
    from smtrading.brokers.live.protect import render_live_activity
    from smtrading.telegram.render import Names

    pid, _ = await _real_portfolio_holding(maker, redis, qs)
    oid = await _synthetic(maker, pid)
    await _kill(maker, True)
    await _tick(maker, redis, qs, "94.00", "94.10", "94.05")
    (alert,) = await _alerts(maker, oid)
    text = render_live_activity(alert, Names(portfolios={pid: "Reale USA"}), "Europe/Rome")
    assert text.startswith("🔴 REALE · stop scattato ma bloccato")
    assert "Reale USA" in text and "AAPL" in text
    async with maker() as s:
        n = await s.scalar(select(func.count()).select_from(Activity).where(
            Activity.type == "live.stop_blocked"))
    assert n == 1


# -- revisione indipendente 16/12 ------------------------------------------------------------

async def test_a_held_stop_does_not_fire_once_the_price_is_back_above_it(maker, redis, qs):
    """Revisione 16/12: the block is lifted after the price came back above the stop: the
    stop stays watched (nothing handed to BrokerSync, no second alert) and fires only when
    the price crosses it again."""
    pid, link_id = await _real_portfolio_holding(maker, redis, qs)
    oid = await _synthetic(maker, pid)
    await _kill(maker, True)
    await _tick(maker, redis, qs, "94.00", "94.10", "94.05")  # fired, held
    assert _watched(await _order(maker, oid))
    await _kill(maker, False)
    await _tick(maker, redis, qs, "99.00", "99.10", "99.05")  # back above: nothing
    await _sync_tick(maker, redis, qs)
    o = await _order(maker, oid)
    assert _watched(o), (o.status, o.broker_status, o.reject_code)
    assert len(await _alerts(maker, oid)) == 1
    await _tick(maker, redis, qs, "94.50", "94.60", "94.55")  # through it again
    o = await _order(maker, oid)
    assert o.status == OrderStatus.triggered and o.broker_link_id == link_id


async def test_a_held_stop_while_its_oco_target_is_watched_never_sends_two_legs(
        maker, redis, qs):
    """Revisione 16/12: a held stop (kill switch) leaves its OCO target as it was; once the
    switch is off only the stop is handed over and the target waits (oco_in_flight)."""
    pid, link_id = await _real_portfolio_holding(maker, redis, qs)
    oid = await _synthetic(maker, pid)
    group = uuid.uuid4()
    async with maker() as s:
        (await s.get(Order, oid)).oco_group_id = group
        t = Order(portfolio_id=pid, symbol="AAPL", side=OrderSide.sell, type=OrderType.limit,
                  qty=TEN, limit_price=D("110.00"), status=OrderStatus.pending,
                  synthetic=True, reduce_only=True, source="agent", agent_id="agent-1",
                  oco_group_id=group)
        s.add(t)
        await s.commit()
        tid = t.id
    await _kill(maker, True)
    await _tick(maker, redis, qs, "94.00", "94.10", "94.05")
    await _sync_tick(maker, redis, qs)
    assert _watched(await _order(maker, oid))
    assert _watched(await _order(maker, tid))
    await _kill(maker, False)
    await _tick(maker, redis, qs, "94.00", "94.10", "94.05")
    o, t = await _order(maker, oid), await _order(maker, tid)
    assert o.broker_status == BrokerState.TO_SEND and o.broker_link_id == link_id
    assert t.broker_link_id is None and t.status == OrderStatus.pending
    await _tick(maker, redis, qs, "111.00", "111.10", "111.05")  # the target's price
    t = await _order(maker, tid)
    assert t.broker_link_id is None and t.broker_status is None  # suspended
