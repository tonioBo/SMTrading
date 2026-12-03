"""03/12 incident (GIO): the Execution Supervisor sent the same proposal twice
(PROP-GIO-20261203-1936-1 then its -r1, 20 s later) and bought TSLA twice. An agent's entry
for a proposal is refused with DUPLICATE_PROPOSAL while another entry of that proposal is
open or filled; exits, closes and the admin's orders are never checked."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.engine.models import Order, OrderSide, OrderStatus, OrderType
from smtrading.engine.quotesource import FakeQuoteSource
from smtrading.engine.service import (
    PlaceOrderRequest,
    cancel_order,
    close_position,
    place_bracket_order,
    place_oco_order,
    place_order,
    proposal_base,
)
from smtrading.portfolios.service import create_portfolio
from smtrading.seed import run_seed

D = Decimal
OPEN = datetime(2026, 11, 10, 15, 0, tzinfo=UTC)  # Tuesday: NASDAQ open
BASE = "PROP-GIO-20261203-1936-1"


@pytest.fixture
async def seeded(db_session):
    await run_seed(db_session)


@pytest.fixture
def qs():
    q = FakeQuoteSource()
    q.set_fx("EUR", "USD", D("1.25"))
    q.set_quote("AAPL", D("199.90"), D("200.00"), D("199.95"))
    q.set_quote("MSFT", D("399.90"), D("400.00"), D("399.95"))
    return q


@pytest.fixture
async def p(db_session, seeded):
    return await create_portfolio(
        db_session, name=f"DP-{uuid.uuid4().hex[:8]}", initial_cash=D(100000), leverage=D(1),
    )


def _req(p, cid, symbol="AAPL", side=OrderSide.buy, type=OrderType.market, **kw):
    kw.setdefault("qty", D(1))
    kw.setdefault("agent_id", str(uuid.uuid4()))
    return PlaceOrderRequest(portfolio_id=p.id, symbol=symbol, side=side, type=type,
                             client_order_id=cid, **kw)


async def _bracket(session, qs, req):
    return await place_bracket_order(session, qs, req, take_profit=D(220), stop_loss=D(180),
                                     now=OPEN)


async def _count(session, p) -> int:
    return await session.scalar(
        select(func.count()).select_from(Order).where(Order.portfolio_id == p.id))


def test_proposal_base():
    assert proposal_base(BASE) == BASE
    assert proposal_base(BASE + "-r1") == BASE
    assert proposal_base(BASE + "-v2-r1") == BASE
    assert proposal_base("PROP-GIO-20261203-1936-12") == "PROP-GIO-20261203-1936-12"
    assert proposal_base("CLOSE-GIO-1") is None and proposal_base(None) is None
    assert proposal_base(BASE + "-tp") is None


async def test_the_incident_retry_of_a_filled_entry_is_refused(db_session, qs, p):
    entry, *_ = await _bracket(db_session, qs, _req(p, BASE))
    assert entry.status == OrderStatus.filled
    before = await _count(db_session, p)

    with pytest.raises(SMTError) as e:
        await _bracket(db_session, qs, _req(p, BASE + "-r1"))
    assert e.value.code == ErrorCode.DUPLICATE_PROPOSAL
    assert f"la proposta {BASE} ha già un ingresso aperto o eseguito oggi" in e.value.message
    assert str(entry.id) in e.value.message and "filled" in e.value.message
    assert e.value.details["order_id"] == str(entry.id)
    assert await _count(db_session, p) == before  # nothing stored

    # a replay of the same id still returns the same order (idempotency first)
    again, *_ = await _bracket(db_session, qs, _req(p, BASE))
    assert again.id == entry.id


async def test_a_pending_entry_blocks_a_new_version(db_session, qs, p):
    await _bracket(db_session, qs, _req(p, BASE, type=OrderType.limit, limit_price=D(190)))
    with pytest.raises(SMTError) as e:
        await _bracket(db_session, qs, _req(p, BASE + "-v2", type=OrderType.limit,
                                            limit_price=D(191)))
    assert e.value.code == ErrorCode.DUPLICATE_PROPOSAL and "pending" in e.value.message
    with pytest.raises(SMTError) as e:
        await place_order(db_session, qs, _req(p, BASE + "-r1"), now=OPEN)
    assert e.value.code == ErrorCode.DUPLICATE_PROPOSAL


async def test_new_version_after_cancel_is_accepted(db_session, qs, p):
    entry, *_ = await _bracket(db_session, qs, _req(p, BASE, type=OrderType.limit,
                                                    limit_price=D(190)))
    await cancel_order(db_session, entry.id, by="agent")
    v2, *_ = await _bracket(db_session, qs, _req(p, BASE + "-v2"))
    assert v2.status == OrderStatus.filled


async def test_resend_after_rejection_is_accepted(db_session, qs, p):
    with pytest.raises(SMTError) as e:
        await _bracket(db_session, qs, _req(p, BASE, qty=D(100000)))
    assert e.value.code != ErrorCode.DUPLICATE_PROPOSAL
    r1, *_ = await _bracket(db_session, qs, _req(p, BASE + "-r1"))
    assert r1.status == OrderStatus.filled


async def test_other_proposal_on_the_same_symbol_is_accepted(db_session, qs, p):
    await _bracket(db_session, qs, _req(p, BASE))
    other, *_ = await _bracket(db_session, qs, _req(p, "PROP-GIO-20261203-1936-2"))
    assert other.status == OrderStatus.filled
    later, *_ = await _bracket(db_session, qs, _req(p, "PROP-GIO-20261203-2005-1"))
    assert later.status == OrderStatus.filled


async def test_same_proposal_in_another_portfolio_is_accepted(db_session, qs, p):
    q = await create_portfolio(
        db_session, name=f"DP-{uuid.uuid4().hex[:8]}", initial_cash=D(100000), leverage=D(1),
    )
    await _bracket(db_session, qs, _req(p, BASE))
    entry, *_ = await _bracket(db_session, qs, _req(q, BASE + "-r1"))
    assert entry.status == OrderStatus.filled


async def test_exits_and_closes_are_not_checked(db_session, qs, p):
    await place_order(db_session, qs, _req(p, BASE, qty=D(3)), now=OPEN)
    # a protective OCO and a plain sell (the other side) carrying the proposal id
    await place_oco_order(
        db_session, qs,
        _req(p, BASE + "-r1", side=OrderSide.sell, type=OrderType.limit, limit_price=D(230)),
        _req(p, BASE + "-r2", side=OrderSide.sell, type=OrderType.stop, stop_price=D(170)),
        now=OPEN,
    )
    sell = await place_order(db_session, qs, _req(p, BASE + "-r3", side=OrderSide.sell),
                             now=OPEN)
    assert sell.status == OrderStatus.filled
    close = await close_position(db_session, qs, p.id, "AAPL", D(1), now=OPEN,
                                 client_order_id=BASE + "-r4")
    assert close.reduce_only


async def test_admin_and_system_orders_are_not_checked(db_session, qs, p):
    await _bracket(db_session, qs, _req(p, BASE))
    admin = await place_order(
        db_session, qs, _req(p, BASE + "-r1", agent_id=None, source="admin"), now=OPEN)
    assert admin.status == OrderStatus.filled
    no_agent = await place_order(db_session, qs, _req(p, BASE + "-r2", agent_id=None),
                                 now=OPEN)
    assert no_agent.status == OrderStatus.filled
