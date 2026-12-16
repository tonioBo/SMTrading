"""Matteo 16/12 (approved proposals of the K1 work):

(2) a synthetic TARGET of a real portfolio (a limit exit kept by SMTrading, sent at
market when reached) that fires while the kill switch is on, the portfolio is locked, the
link is not armed or the gate refuses it, gets the K1 treatment of the stops: not sent,
never rejected, watched again (`pending`), a critical «obiettivo scattato ma bloccato»
alert once per order, and it fires by itself once the block is lifted.

(1) a stop (or a synthetic target) protecting a real position that the BROKER refuses
after the send (at placement or later) raises a critical Telegram alert at once, once
per order.

Same set-up as test_stop_blocked: a real-money link without keys and a position bought on
the simulator before linking; the adapter's placement is replaced where a broker answer is
needed (nothing leaves the process: respx refuses any request).
"""

import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest
import respx
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.activity.models import Activity, ActivityLevel
from smtrading.brokers.base import BrokerOrder
from smtrading.brokers.live.alpaca_live import AlpacaLiveAdapter
from smtrading.brokers.models import BrokerLink
from smtrading.brokers.sync import BrokerSync
from smtrading.common.db import make_engine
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
TARGET = D("110.00")
TEN = D(10)
REFUSED = "insufficient qty available for order (requested: 10, available: 0)"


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


async def _real_portfolio_holding(maker, redis, qs) -> tuple[uuid.UUID, uuid.UUID]:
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
            qty=TEN), now=OPEN)
        p.broker_link_id = link_id
        await s.commit()
        await dispatch_post_commit(s, redis)
    return pid, link_id


async def _target(maker, pid, *, side=OrderSide.sell, price=TARGET,
                  reduce_only=True) -> uuid.UUID:
    """A synthetic target (limit exit) watched by SMTrading, as the REA/RIT exits are."""
    async with maker() as s:
        o = Order(portfolio_id=pid, symbol="AAPL", side=side, type=OrderType.limit, qty=TEN,
                  limit_price=price, status=OrderStatus.pending, synthetic=True,
                  reduce_only=reduce_only, source="agent", agent_id="agent-1")
        s.add(o)
        await s.commit()
        return o.id


async def _stop(maker, pid) -> uuid.UUID:
    async with maker() as s:
        o = Order(portfolio_id=pid, symbol="AAPL", side=OrderSide.sell, type=OrderType.stop,
                  qty=TEN, stop_price=STOP, status=OrderStatus.pending, synthetic=True,
                  reduce_only=True, source="agent", agent_id="agent-1")
        s.add(o)
        await s.commit()
        return o.id


async def _tick(maker, redis, qs, bid: str, ask: str, last: str | None = None) -> int:
    qs.set_quote("AAPL", D(bid), D(ask), D(last) if last else None, ts=OPEN)
    return await OrderProcessor(maker, redis, qs, clock=Clock(OPEN)).on_tick(
        "AAPL", qs._quotes["AAPL"])


async def _sync_tick(maker, redis, qs) -> None:
    with respx.mock(assert_all_mocked=True, assert_all_called=False):
        await BrokerSync(maker, redis, qs, None, clock=Clock(OPEN)).tick()


async def _order(maker, oid) -> Order:
    async with maker() as s:
        return await s.get(Order, oid)


async def _alerts(maker, oid, kind: str) -> list[Activity]:
    async with maker() as s:
        return list(await s.scalars(
            select(Activity).where(Activity.type == f"live.{kind}",
                                   Activity.data["order_id"].astext == str(oid))))


async def _any_alert(maker, oid) -> list[Activity]:
    async with maker() as s:
        return list(await s.scalars(
            select(Activity).where(Activity.type.in_((
                "live.stop_blocked", "live.target_blocked", "live.stop_rejected",
                "live.target_rejected")), Activity.data["order_id"].astext == str(oid))))


async def _kill(maker, on: bool) -> None:
    async with maker() as s:
        await set_kill_switch(s, on)
        await s.commit()


def _watched(o: Order) -> bool:
    return (o.status == OrderStatus.pending and o.broker_link_id is None
            and o.broker_status is None and o.reject_code is None)


def _handed(o: Order, link_id) -> bool:
    return o.broker_link_id == link_id and o.broker_status == BrokerState.TO_SEND


# -- (2) a real synthetic target blocked: held, alerted once, resumes -----------------------

async def test_kill_switch_holds_a_fired_real_target_alerts_once_and_resumes(maker, redis, qs):
    pid, link_id = await _real_portfolio_holding(maker, redis, qs)
    oid = await _target(maker, pid)
    await _kill(maker, True)
    await _tick(maker, redis, qs, "111.00", "111.10", "111.05")  # through the target
    await _sync_tick(maker, redis, qs)
    o = await _order(maker, oid)
    assert _watched(o), (o.status, o.broker_status, o.reject_code)
    (alert,) = await _alerts(maker, oid, "target_blocked")
    assert alert.level == ActivityLevel.critical and alert.telegram == "pending"
    assert "Obiettivo AAPL" in alert.summary and "kill switch" in alert.summary
    assert "bloccato" in alert.summary and alert.portfolio_id == pid
    for _ in range(3):
        await _tick(maker, redis, qs, "112.00", "112.10", "112.05")
        await _sync_tick(maker, redis, qs)
    assert _watched(await _order(maker, oid))
    assert len(await _alerts(maker, oid, "target_blocked")) == 1
    await _kill(maker, False)
    await _tick(maker, redis, qs, "112.00", "112.10", "112.05")
    o = await _order(maker, oid)
    assert _handed(o, link_id), (o.status, o.broker_status, o.reject_code)


async def test_locked_portfolio_holds_a_fired_real_target(maker, redis, qs):
    pid, link_id = await _real_portfolio_holding(maker, redis, qs)
    oid = await _target(maker, pid)
    async with maker() as s:
        (await s.get(Portfolio, pid)).status = PortfolioStatus.locked
        await s.commit()
    await _tick(maker, redis, qs, "111.00", "111.10", "111.05")
    await _sync_tick(maker, redis, qs)
    assert _watched(await _order(maker, oid))
    (alert,) = await _alerts(maker, oid, "target_blocked")
    assert "portafoglio" in alert.summary
    async with maker() as s:
        (await s.get(Portfolio, pid)).status = PortfolioStatus.active
        await s.commit()
    await _tick(maker, redis, qs, "111.00", "111.10", "111.05")
    assert _handed(await _order(maker, oid), link_id)


async def test_kill_switch_turned_on_after_a_target_fired_puts_it_back(maker, redis, qs):
    """Handed to BrokerSync with the switch off; the switch is on before the send: back to
    watching (BrokerSync's refusal), alerted once, handed over again once it is off."""
    pid, link_id = await _real_portfolio_holding(maker, redis, qs)
    oid = await _target(maker, pid)
    await _tick(maker, redis, qs, "111.00", "111.10", "111.05")
    assert _handed(await _order(maker, oid), link_id)
    await _kill(maker, True)
    await _sync_tick(maker, redis, qs)
    o = await _order(maker, oid)
    assert _watched(o), (o.status, o.broker_status, o.reject_code)
    assert len(await _alerts(maker, oid, "target_blocked")) == 1
    await _kill(maker, False)
    await _tick(maker, redis, qs, "111.00", "111.10", "111.05")
    assert _handed(await _order(maker, oid), link_id)


async def test_gate_closed_on_a_fired_real_target_puts_it_back(maker, redis, qs, monkeypatch):
    pid, _ = await _real_portfolio_holding(maker, redis, qs)
    oid = await _target(maker, pid)
    await _tick(maker, redis, qs, "111.00", "111.10", "111.05")

    async def flip(self, instruments=()):
        async with maker() as s:
            await set_kill_switch(s, True)
            await s.commit()

    monkeypatch.setattr(AlpacaLiveAdapter, "prepare", flip)
    await _sync_tick(maker, redis, qs)
    o = await _order(maker, oid)
    assert _watched(o), (o.status, o.broker_status, o.reject_code)
    assert len(await _alerts(maker, oid, "target_blocked")) == 1


async def test_an_opening_limit_is_still_refused_by_the_kill_switch(maker, redis, qs):
    """Only an exit of a real position waits: a synthetic buy limit adding to the long
    position is refused by the kill switch as before, with no alert."""
    pid, _ = await _real_portfolio_holding(maker, redis, qs)
    oid = await _target(maker, pid, side=OrderSide.buy, price=D("99.00"), reduce_only=False)
    await _kill(maker, True)
    await _tick(maker, redis, qs, "98.00", "98.10", "98.05")
    await _sync_tick(maker, redis, qs)
    o = await _order(maker, oid)
    assert o.status == OrderStatus.rejected, (o.status, o.broker_status, o.reject_code)
    assert await _any_alert(maker, oid) == []


async def test_the_target_alert_reaches_telegram_as_a_real_money_alert(maker, redis, qs):
    from smtrading.brokers.live.protect import render_live_activity
    from smtrading.telegram.render import Names

    pid, _ = await _real_portfolio_holding(maker, redis, qs)
    oid = await _target(maker, pid)
    await _kill(maker, True)
    await _tick(maker, redis, qs, "111.00", "111.10", "111.05")
    (alert,) = await _alerts(maker, oid, "target_blocked")
    text = render_live_activity(alert, Names(portfolios={pid: "Reale USA"}), "Europe/Rome")
    assert text.startswith("🔴 REALE · obiettivo scattato ma bloccato")
    assert "Reale USA" in text and "AAPL" in text


# -- (1) the broker refuses a real stop after the send: critical alert, once ---------------

def _broker(monkeypatch, *, place: BrokerOrder, later: BrokerOrder | None = None) -> None:
    """The live adapter answers with `place` on placement and `later` on a read."""

    async def prepare(self, instruments=()):
        return None

    async def place_order(self, order, instrument):
        return place

    async def get_order(self, broker_order_id):
        return later

    monkeypatch.setattr(AlpacaLiveAdapter, "prepare", prepare)
    monkeypatch.setattr(AlpacaLiveAdapter, "supports", lambda self, o, i: True)
    monkeypatch.setattr(AlpacaLiveAdapter, "place_order", place_order)
    monkeypatch.setattr(AlpacaLiveAdapter, "get_order", get_order)


def _rejected(message=REFUSED) -> BrokerOrder:
    return BrokerOrder("", "rejected", D(0), None, message, {})


async def test_broker_refusing_a_real_stop_at_placement_alerts_at_once(maker, redis, qs,
                                                                       monkeypatch):
    pid, _ = await _real_portfolio_holding(maker, redis, qs)
    oid = await _stop(maker, pid)
    _broker(monkeypatch, place=_rejected())
    await _tick(maker, redis, qs, "94.00", "94.10", "94.05")
    await _sync_tick(maker, redis, qs)
    o = await _order(maker, oid)
    assert o.status == OrderStatus.rejected, (o.status, o.broker_status, o.reject_code)
    (alert,) = await _alerts(maker, oid, "stop_rejected")
    assert alert.level == ActivityLevel.critical and alert.telegram == "pending"
    assert "Stop AAPL" in alert.summary and "rifiutato dal broker" in alert.summary
    assert REFUSED in alert.summary and alert.portfolio_id == pid
    for _ in range(2):
        await _sync_tick(maker, redis, qs)
    assert len(await _alerts(maker, oid, "stop_rejected")) == 1


async def test_broker_refusing_a_real_stop_after_accepting_it_alerts_at_once(
        maker, redis, qs, monkeypatch):
    """Accepted at placement, refused when read back (the `_finish` path)."""
    pid, _ = await _real_portfolio_holding(maker, redis, qs)
    oid = await _stop(maker, pid)
    _broker(monkeypatch, place=BrokerOrder("B-1", "new", D(0), None, None, {}),
            later=BrokerOrder("B-1", "rejected", D(0), None, REFUSED, {}))
    await _tick(maker, redis, qs, "94.00", "94.10", "94.05")
    for _ in range(3):
        await _sync_tick(maker, redis, qs)
    o = await _order(maker, oid)
    assert o.status == OrderStatus.rejected, (o.status, o.broker_status, o.reject_code)
    (alert,) = await _alerts(maker, oid, "stop_rejected")
    assert alert.level == ActivityLevel.critical and REFUSED in alert.summary


async def test_broker_refusing_a_real_target_alerts_at_once(maker, redis, qs, monkeypatch):
    pid, _ = await _real_portfolio_holding(maker, redis, qs)
    oid = await _target(maker, pid)
    _broker(monkeypatch, place=_rejected())
    await _tick(maker, redis, qs, "111.00", "111.10", "111.05")
    await _sync_tick(maker, redis, qs)
    assert (await _order(maker, oid)).status == OrderStatus.rejected
    (alert,) = await _alerts(maker, oid, "target_rejected")
    assert "Obiettivo AAPL" in alert.summary and "rifiutato dal broker" in alert.summary


async def test_broker_refusing_an_opening_order_raises_no_exit_alert(maker, redis, qs,
                                                                     monkeypatch):
    pid, _ = await _real_portfolio_holding(maker, redis, qs)
    oid = await _target(maker, pid, side=OrderSide.buy, price=D("99.00"), reduce_only=False)
    _broker(monkeypatch, place=_rejected("insufficient buying power"))
    await _tick(maker, redis, qs, "98.00", "98.10", "98.05")
    await _sync_tick(maker, redis, qs)
    assert (await _order(maker, oid)).status == OrderStatus.rejected
    assert await _any_alert(maker, oid) == []


async def test_the_rejection_alert_reaches_telegram_as_a_real_money_alert(
        maker, redis, qs, monkeypatch):
    from smtrading.brokers.live.protect import render_live_activity
    from smtrading.telegram.render import Names

    pid, _ = await _real_portfolio_holding(maker, redis, qs)
    oid = await _stop(maker, pid)
    _broker(monkeypatch, place=_rejected())
    await _tick(maker, redis, qs, "94.00", "94.10", "94.05")
    await _sync_tick(maker, redis, qs)
    (alert,) = await _alerts(maker, oid, "stop_rejected")
    text = render_live_activity(alert, Names(portfolios={pid: "Reale USA"}), "Europe/Rome")
    assert text.startswith("🔴 REALE · stop rifiutato dal broker")


# -- revisione 16/12: the alert is sent after K3 and says the rest is protected only if it is

async def test_a_partial_fill_refused_after_reprotecting_the_rest_says_so(
        maker, redis, qs, monkeypatch):
    """Accepted, 4 of 10 filled, then refused: K3 puts a stop on the 6 left first, and
    the alert says the stop was put back on the rest."""
    pid, _ = await _real_portfolio_holding(maker, redis, qs)
    oid = await _stop(maker, pid)
    _broker(monkeypatch, place=BrokerOrder("B-2", "new", D(0), None, None, {}),
            later=BrokerOrder("B-2", "rejected", D(4), D("94.00"), REFUSED, {}))
    await _tick(maker, redis, qs, "94.00", "94.10", "94.05")
    for _ in range(3):
        await _sync_tick(maker, redis, qs)
    o = await _order(maker, oid)
    assert o.status == OrderStatus.rejected and o.filled_qty == D(4)
    (alert,) = await _alerts(maker, oid, "stop_rejected")
    assert "rimesso lo stop sul resto (6)" in alert.summary, alert.summary
    assert "NON" not in alert.summary and "senza questa protezione" not in alert.summary
    async with maker() as s:
        rest = await s.get(Order, uuid.UUID(alert.data["rest_order_id"]))
    assert (rest.qty, rest.status, rest.synthetic) == (D(6), OrderStatus.pending, True)


async def test_a_partial_fill_refused_without_a_rest_order_says_it_was_not_put_back(
        maker, redis, qs, monkeypatch):
    """A stop resting at the broker (not synthetic) filled 4 of 10 then refused: K3 puts
    nothing back (only synthetic exits): the alert must not claim it did."""
    pid, link_id = await _real_portfolio_holding(maker, redis, qs)
    async with maker() as s:
        o = Order(portfolio_id=pid, symbol="AAPL", side=OrderSide.sell, type=OrderType.stop,
                  qty=TEN, stop_price=STOP, status=OrderStatus.pending, synthetic=False,
                  reduce_only=True, source="agent", agent_id="agent-1",
                  broker_link_id=link_id, broker_status=BrokerState.TO_SEND)
        s.add(o)
        await s.commit()
        oid = o.id
    _broker(monkeypatch, place=BrokerOrder("B-3", "new", D(0), None, None, {}),
            later=BrokerOrder("B-3", "rejected", D(4), D("94.00"), REFUSED, {}))
    for _ in range(3):
        await _sync_tick(maker, redis, qs)
    o = await _order(maker, oid)
    assert o.status == OrderStatus.rejected and o.filled_qty == D(4), (
        o.status, o.filled_qty, o.broker_status)
    (alert,) = await _alerts(maker, oid, "stop_rejected")
    assert "NON è stato rimesso lo stop" in alert.summary, alert.summary
    assert "senza questa protezione" in alert.summary
