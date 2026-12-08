# ruff: noqa: C408
"""Option orders through the engine (spec opzioni §4, §8): shapes, market close at the bid,
the kill switch, cash only."""

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.engine.models import OrderSide, OrderStatus, OrderType, TimeInForce
from smtrading.engine.quotesource import FakeQuoteSource
from smtrading.engine.service import (
    PlaceOrderRequest,
    place_bracket_order,
    place_oco_order,
    place_order,
)
from smtrading.instruments.models import AssetClass, Instrument, InstrumentSource
from smtrading.ledger.models import AccountKind, JournalType
from smtrading.ledger.service import LineSpec, get_or_create_account, post_journal
from smtrading.options import switch
from smtrading.options.models import OptionContract
from smtrading.portfolios.service import create_portfolio
from smtrading.positions.models import Position
from smtrading.risk.checks import pre_trade_check
from smtrading.risk.models import RiskProfile
from smtrading.risk.settings import set_kill_switch
from smtrading.seed import run_seed

D = Decimal
OCC = "AAPL270115C00200000"
NOW = datetime(2026, 12, 9, 16, 0, tzinfo=UTC)  # Wednesday 11:00 in New York


@pytest.fixture(autouse=True)
def _switch_cache():
    switch.invalidate_options_switch()
    yield
    switch.invalidate_options_switch()


@pytest.fixture
async def seeded(db_session):
    await run_seed(db_session)
    db_session.add(Instrument(
        symbol=OCC, name=OCC, asset_class=AssetClass.us_option, market="NASDAQ",
        currency="USD", lot_size=D(100), tick_size=D("0.01"), shortable=False, active=True,
        provider_symbols={}, source=InstrumentSource.auto))
    await db_session.flush()
    db_session.add(OptionContract(
        symbol=OCC, underlying="AAPL", root="AAPL", expiry=date(2027, 1, 15), strike=D(200),
        right="call", style="american", multiplier=100, standard=True, penny=True,
        tradable=True))
    await db_session.flush()
    await switch.set_options_switch(db_session, on=True, actor="t")


@pytest.fixture
def qs():
    q = FakeQuoteSource()
    q.set_fx("EUR", "USD", D("1.25"))
    q.set_quote("AAPL", D("219.90"), D("220.10"), D("220.00"), ts=NOW)
    q.set_quote(OCC, D("1.40"), D("1.50"), None, ts=NOW)
    return q


async def _portfolio(session, *, cash=10000, leverage=1, held=0):
    prof = RiskProfile(name=f"K-{uuid.uuid4().hex[:6]}", options_enabled=True)
    session.add(prof)
    p = await create_portfolio(session, name=f"K-{uuid.uuid4().hex[:8]}", initial_cash=D(cash))
    await session.flush()
    p.risk_profile_id, p.options_enabled, p.leverage = prof.id, True, D(leverage)
    if held:
        acct = await get_or_create_account(session, portfolio_id=p.id, asset=OCC,
                                           kind=AccountKind.position)
        eq = await get_or_create_account(session, portfolio_id=None, asset=OCC,
                                         kind=AccountKind.system_equity)
        await post_journal(session, type=JournalType.TRADE,
                           lines=[LineSpec(acct.id, D(held)), LineSpec(eq.id, D(-held))],
                           author_type="system", author_id=None,
                           allow_negative=frozenset({AccountKind.position}))
        session.add(Position(portfolio_id=p.id, symbol=OCC, qty=D(held), avg_price=D("1.2")))
    await session.flush()
    return p


def _req(p, **kw):
    base = dict(portfolio_id=p.id, symbol=OCC, side=OrderSide.buy, type=OrderType.limit,
                tif=TimeInForce.day, qty=D(100), limit_price=D("1.30"), source="admin")
    return PlaceOrderRequest(**{**base, **kw})


async def test_shapes_refused(db_session, seeded, qs):
    p = await _portfolio(db_session)
    for kw in (dict(tif=TimeInForce.gtc), dict(type=OrderType.stop, limit_price=None,
                                                 stop_price=D("1.6")),
               dict(type=OrderType.market, limit_price=None, qty=None, notional=D(150)),
               dict(type=OrderType.trailing_stop, limit_price=None, trail_pct=D(5)),
               dict(valid_until="close"), dict(day_trade=True),
               dict(type=OrderType.market, limit_price=None)):
        with pytest.raises(SMTError) as e:
            await place_order(db_session, qs, _req(p, **kw), now=NOW)
        assert e.value.code == ErrorCode.OPTION_RULE, (kw, e.value.message)
    with pytest.raises(SMTError) as e:
        await place_bracket_order(db_session, qs, _req(p), take_profit=D(3), stop_loss=D(1),
                                  now=NOW)
    assert e.value.code == ErrorCode.OPTION_RULE
    with pytest.raises(SMTError) as e:
        await place_oco_order(db_session, qs, _req(p, side=OrderSide.sell, limit_price=D(3)),
                              _req(p, side=OrderSide.sell, type=OrderType.stop,
                                   limit_price=None, stop_price=D(1)), now=NOW)
    assert e.value.code == ErrorCode.OPTION_RULE


async def test_market_close_becomes_limit_at_bid(db_session, seeded, qs):
    p = await _portfolio(db_session, held=200)
    order = await place_order(db_session, qs, _req(p, side=OrderSide.sell, type=OrderType.market,
                                                   limit_price=None), now=NOW)
    assert order.type == OrderType.limit and order.limit_price == D("1.40")
    assert order.reduce_only is True
    qs.set_quote(OCC, None, D("1.50"), None, ts=NOW)
    with pytest.raises(SMTError) as e:
        await place_order(db_session, qs, _req(p, side=OrderSide.sell, type=OrderType.market,
                                               limit_price=None, qty=D(100)), now=NOW)
    assert e.value.code == ErrorCode.PROVIDER_UNAVAILABLE


async def test_market_close_retry_with_same_client_order_id_is_idempotent(
        db_session, seeded, qs):
    """Minor 6: a market sell-to-close retried with its client_order_id after the bid moved
    (or vanished) gives back the first order, not «reused with different parameters»."""
    p = await _portfolio(db_session, held=200)
    req = _req(p, side=OrderSide.sell, type=OrderType.market, limit_price=None,
               client_order_id="close-opt-1")
    first = await place_order(db_session, qs, req, now=NOW)
    qs.set_quote(OCC, D("1.35"), D("1.45"), None, ts=NOW)
    assert (await place_order(db_session, qs, req, now=NOW)).id == first.id
    qs.set_quote(OCC, None, D("1.45"), None, ts=NOW)
    assert (await place_order(db_session, qs, req, now=NOW)).id == first.id
    # a different quantity under the same id is still refused
    qs.set_quote(OCC, D("1.35"), D("1.45"), None, ts=NOW)
    with pytest.raises(SMTError) as e:
        await place_order(db_session, qs, _req(p, side=OrderSide.sell, type=OrderType.market,
                                               limit_price=None, qty=D(200),
                                               client_order_id="close-opt-1"), now=NOW)
    assert "reused" in e.value.message


async def test_switching_off_cancels_resting_buy_to_open(db_session, seeded, qs):
    """Minor 4: switching the system off cancels the resting option buys (opens); the
    sells to close stay."""
    from smtrading.engine.models import OPEN_STATUSES, OrderStatus

    p = await _portfolio(db_session, held=100)
    buy = await place_order(db_session, qs, _req(p), now=NOW)  # 1.30 < ask 1.50: rests
    sell = await place_order(db_session, qs, _req(p, side=OrderSide.sell,
                                                   limit_price=D("1.90")), now=NOW)
    assert buy.status in OPEN_STATUSES and sell.status in OPEN_STATUSES
    await switch.set_options_switch(db_session, on=False, actor="t")
    await db_session.refresh(buy)
    await db_session.refresh(sell)
    assert buy.status == OrderStatus.canceled
    assert sell.status in OPEN_STATUSES


async def test_naked_sell_refused(db_session, seeded, qs):
    p = await _portfolio(db_session)
    res = await pre_trade_check(
        db_session, qs, portfolio=p, instrument=await db_session.get(Instrument, OCC),
        side=OrderSide.sell, qty=D(100), notional=None, order_type=OrderType.limit,
        limit_price=D("1.40"), stop_price=None, now=NOW)
    assert res.ok is False and res.code == ErrorCode.SHORT_NOT_ALLOWED


async def test_kill_switch_allows_sell_to_close(db_session, seeded, qs):
    p = await _portfolio(db_session, held=100)
    await set_kill_switch(db_session, True)
    order = await place_order(db_session, qs, _req(p, side=OrderSide.sell, limit_price=D("1.60")),
                              now=NOW)
    assert order.status in (OrderStatus.pending, OrderStatus.filled)
    with pytest.raises(SMTError) as e:
        await place_order(db_session, qs, _req(p), now=NOW)
    assert e.value.code == ErrorCode.KILL_SWITCH_ACTIVE


async def test_switch_off_only_sell_to_close(db_session, seeded, qs):
    p = await _portfolio(db_session, held=100)
    await switch.set_options_switch(db_session, on=False, actor="t")
    order = await place_order(db_session, qs, _req(p, side=OrderSide.sell, limit_price=D("1.60")),
                              now=NOW)
    assert order.reduce_only
    with pytest.raises(SMTError) as e:
        await place_order(db_session, qs, _req(p), now=NOW)
    assert e.value.code == ErrorCode.SYMBOL_NOT_ALLOWED


async def test_cash_only_even_with_leverage(db_session, seeded, qs):
    p = await _portfolio(db_session, cash=100, leverage=4)
    res = await pre_trade_check(
        db_session, qs, portfolio=p, instrument=await db_session.get(Instrument, OCC),
        side=OrderSide.buy, qty=D(100), notional=None, order_type=OrderType.limit,
        limit_price=D("1.50"), stop_price=None, now=NOW)
    # 150 $ = 120 €: within leverage (400 €), beyond the 100 € of cash
    assert res.ok is False, res
    assert res.details["rule"] in ("cash_only", "max_pct")
