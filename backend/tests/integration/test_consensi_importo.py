"""The owner's amount (12/12/2026 23:40): what a RIC-n / LAB-n strategy, copies included, may have open on all the
real portfolios together; checked at every agent's entry."""

# ruff: noqa: F811  (fixtures imported, then requested)

import asyncio
import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from general_view import link_real_money
from test_consensi_reali import MATTEO, _copia, _lab, _pf, _ric_pronta
from test_ricerca_lavoro import OPEN, RSI, SYM, _no_closures, _qs, _settings, _status, sm  # noqa: F401

from smtrading.activity.models import Decision
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.consensi import service as consensi
from smtrading.engine.execution import execute_fill
from smtrading.engine.models import Order, OrderSide, OrderStatus, OrderType, TimeInForce
from smtrading.engine.quotesource import FakeMarketData
from smtrading.engine.service import (
    PlaceOrderRequest,
    _check_importo,
    modify_order,
    place_order,
    preview_order,
)
from smtrading.events import discard_post_commit
from smtrading.instruments.service import get_instrument
from smtrading.portfolios.models import Portfolio
from smtrading.seed import run_seed

D = Decimal


async def _chiede(s, qs, p, ref, *, qty=None, notional=None, limit=None, side=OrderSide.buy, symbol=SYM, **kw):
    """The check alone (the engine's hook), as at an agent's entry."""
    req = PlaceOrderRequest(portfolio_id=p.id, symbol=symbol, side=side, qty=qty, notional=notional, limit_price=limit,
                            type=OrderType.limit if limit else OrderType.market, client_order_id=ref,
                            source="agent", **kw)
    await _check_importo(s, qs, req, p, await get_instrument(s, symbol))


async def _no(s, qs, p, ref, code=ErrorCode.RISK_LIMIT_EXCEEDED, *words, **kw):
    with pytest.raises(SMTError) as e:
        await _chiede(s, qs, p, ref, **kw)
    assert e.value.code == code, e.value.message
    for w in words:
        assert w in e.value.message, e.value.message
    return e.value


async def _compra(s, qs, p, ref, qty, ask="100", agent=None, source="agent"):
    """A filled buy of `ref` on `p` (linked to the real account only afterwards)."""
    coid = f"PROP-{uuid.uuid4().hex[:10]}" if ref else None
    if ref:
        s.add(Decision(agent_id=agent.id, portfolio_id=p.id, kind="proposal", summary="proposta",
                       details={"ref": coid, "strategy_id": ref}))
        await s.flush()
    qs.set_quote(SYM, D(ask) - D("0.1"), D(ask), D(ask))
    o = await place_order(s, qs, PlaceOrderRequest(
        portfolio_id=p.id, symbol=SYM, side=OrderSide.buy, type=OrderType.market, qty=D(qty), client_order_id=coid,
        source=source), now=OPEN)
    await execute_fill(s, qs, o.id, quote=(await qs.get_quotes([SYM]))[SYM])
    discard_post_commit(s)
    return o


async def _attesa(s, p, ref, qty, limit, *, source="agent"):
    o = Order(id=uuid.uuid4(), portfolio_id=p.id, symbol=SYM, side=OrderSide.buy, type=OrderType.limit,
              tif=TimeInForce.gtc, qty=D(qty), limit_price=D(limit), filled_qty=D(0), status=OrderStatus.pending,
              source=source, client_order_id=ref)
    s.add(o)
    await s.flush()
    return o


async def _ammessa(s, tetto="500"):
    ceo, _, _, c = await _ric_pronta(s)
    await consensi.si(s, c.ref, MATTEO, D(tetto), datetime.now(UTC))
    return ceo, c


async def test_new_order_within_and_over_the_amount(db_session):
    s, qs = db_session, _qs()  # ask 100 USD = 80 EUR
    _, c = await _ammessa(s)
    real, sim = await _pf(s, real=True), await _pf(s, real=False)
    await _chiede(s, qs, real, c.ref, qty=D(6))  # 480
    e = await _no(s, qs, real, c.ref, ErrorCode.RISK_LIMIT_EXCEEDED, c.ref, "560,00 €", "500,00 €", qty=D(7))
    assert e.details["massimo_eur"] == "500.00"
    await _chiede(s, qs, real, c.ref, notional=D(625))  # exactly 500
    await _no(s, qs, real, c.ref, notional=D(626))
    await _chiede(s, qs, real, c.ref, qty=D(12), limit=D(50))
    await _no(s, qs, real, c.ref, qty=D(13), limit=D(50))
    await _no(s, qs, real, c.ref.lower(), qty=D(7))  # however it is written
    await _chiede(s, qs, sim, c.ref, qty=D(1000))  # simulated: no amount
    await _chiede(s, qs, real, c.ref, qty=D(1000), side=OrderSide.sell)  # exits never
    await _chiede(s, qs, real, "STR-1", qty=D(1000))  # another strategy: not this rule's business


async def test_exposure_counts_every_real_portfolio_and_pending_buys(db_session):
    s, qs = db_session, _qs()
    ceo, c = await _ammessa(s)
    a, b, sim = [await _pf(s, real=False) for _ in range(3)]
    await _compra(s, qs, a, c.ref, "2", agent=ceo)
    await _compra(s, qs, sim, c.ref, "4", agent=ceo)  # simulated: not counted
    await link_real_money(s, a.id, b.id)
    await _attesa(s, b, c.ref, 2, 100)
    await _attesa(s, b, "STR-1", 5, 100)  # another strategy's
    await _chiede(s, qs, b, c.ref, qty=D(2))  # 160 + 160 + 160
    await _no(s, qs, b, c.ref, ErrorCode.RISK_LIMIT_EXCEEDED, "320,00 €", "560,00 €", qty=D(3))


async def test_positions_at_cost_or_market_whichever_is_higher(db_session):
    s, qs = db_session, _qs()
    ceo, c = await _ammessa(s)
    p = await _pf(s, real=False)
    await _compra(s, qs, p, c.ref, "4", agent=ceo)  # cost 320
    await link_real_money(s, p.id)
    qs.set_quote(SYM, D("49.9"), D(50), D(50))  # market 160, cost 320
    await _chiede(s, qs, p, c.ref, qty=D(4))  # 320 + 160
    await _no(s, qs, p, c.ref, qty=D(5))
    qs.set_quote(SYM, D("149.9"), D(150), D(150))  # market 480
    await _no(s, qs, p, c.ref, qty=D(1))


async def test_parent_and_copies_share_the_candidate_amount(db_session):
    """Positions the parent opened before the «modificata» count in full."""
    s, qs = db_session, _qs()
    ceo, _, _, c = await _ric_pronta(s, approva=False)
    p = await _pf(s, real=False)
    await _compra(s, qs, p, "STR-9", "4", agent=ceo)  # 320, before
    await link_real_money(s, p.id)
    await _status(s, ceo, "STR-9", "modificata", params=dict(RSI))
    await _copia(s, ceo, params=dict(RSI))  # STR-50
    await consensi.si(s, c.ref, MATTEO, D(500), datetime.now(UTC))
    for ref in ("STR-9", "STR-50"):
        await _chiede(s, qs, p, ref, qty=D(2))
        await _no(s, qs, p, ref, ErrorCode.RISK_LIMIT_EXCEEDED, c.ref, qty=D(3))


async def test_lab_strategy_has_its_amount_too(db_session):
    s, qs = db_session, _qs()
    await run_seed(s)
    ceo = await _lab(s, "LAB-1", "new", "new_reale")
    await _copia(s, ceo, "STR-70", params={"period": 3}, summary="Come LAB-1")
    await consensi.si(s, "LAB-1", MATTEO, D(100), datetime.now(UTC))
    p = await _pf(s, real=True)
    for ref in ("LAB-1", "STR-70"):
        await _chiede(s, qs, p, ref, qty=D(1))
        await _no(s, qs, p, ref, ErrorCode.RISK_LIMIT_EXCEEDED, "LAB-1", qty=D(2))


async def test_refused_when_price_rate_or_owner_of_a_position_is_unknown(db_session):
    s, qs = db_session, _qs()
    ceo, c = await _ammessa(s, "100000")
    p = await _pf(s, real=False)
    await _compra(s, qs, p, c.ref, "1", agent=ceo)
    await link_real_money(s, p.id)
    await _chiede(s, qs, p, c.ref, qty=D(1), limit=D(90))
    senza_prezzo = FakeMarketData()
    senza_prezzo.set_fx("EUR", "USD", D("1.25"))
    await _no(s, senza_prezzo, p, c.ref, ErrorCode.PROVIDER_UNAVAILABLE, "sicurezza", qty=D(1), limit=D(90))
    senza_cambio = FakeMarketData()
    senza_cambio.set_quote(SYM, D("99.9"), D(100), D(100))
    await _no(s, senza_cambio, p, c.ref, ErrorCode.PROVIDER_UNAVAILABLE, "sicurezza", qty=D(1), limit=D(90))
    # an agent's buy of the strategy's symbol without its strategy: it may be this one's
    o = await _attesa(s, p, None, 1, 90)
    await _no(s, qs, p, c.ref, ErrorCode.FORBIDDEN, SYM, "strategia", qty=D(1))
    o.source = "admin"  # the owner's own order is not the strategy's
    await s.flush()
    await _chiede(s, qs, p, c.ref, qty=D(1))


async def test_unattributed_agent_position_refuses_too(db_session):
    s, qs = db_session, _qs()
    _, c = await _ammessa(s, "100000")
    p = await _pf(s, real=False)
    await _compra(s, qs, p, None, "1")
    await link_real_money(s, p.id)
    await _no(s, qs, p, c.ref, ErrorCode.FORBIDDEN, SYM, "strategia", qty=D(1))


async def test_engine_checks_preview_place_and_modify(db_session):
    s, qs = db_session, _qs()
    _, c = await _ammessa(s)
    p = await _pf(s, real=True)
    req = PlaceOrderRequest(portfolio_id=p.id, symbol=SYM, side=OrderSide.buy, type=OrderType.market, qty=D(7),
                            client_order_id=c.ref, source="agent")
    check = await preview_order(s, qs, req, now=OPEN)
    assert not check.ok and check.code == ErrorCode.RISK_LIMIT_EXCEEDED and "Matteo" in check.message
    with pytest.raises(SMTError, match="Matteo"):
        await place_order(s, qs, req, now=OPEN)
    o = await _attesa(s, p, c.ref, 5, 100)
    with pytest.raises(SMTError, match="Matteo"):
        await modify_order(s, qs, o.id, qty=D(7), now=OPEN)
    with pytest.raises(SMTError, match="Matteo"):
        await modify_order(s, qs, o.id, limit_price=D(130), now=OPEN)
    await consensi.no(s, c.ref, MATTEO, datetime.now(UTC))
    with pytest.raises(SMTError, match="Matteo"):
        await modify_order(s, qs, o.id, qty=D(6), now=OPEN)
    assert (await modify_order(s, qs, o.id, qty=D(3), now=OPEN)).qty == D(3)  # smaller: always


async def test_two_orders_at_once_on_two_portfolios_cannot_both_pass(sm):
    """The second waits for the first's transaction, then sees its order."""
    async with sm() as s:
        _, c = await _ammessa(s)
        a, b = await _pf(s, real=True), await _pf(s, real=True)
        ref, ids = c.ref, (a.id, b.id)
        await s.commit()
    async with sm() as s1, sm() as s2:
        p1, p2 = await s1.get(Portfolio, ids[0]), await s2.get(Portfolio, ids[1])
        await _chiede(s1, _qs(), p1, ref, qty=D(4))
        second = asyncio.create_task(_chiede(s2, _qs(), p2, ref, qty=D(4)))
        await asyncio.sleep(0.5)
        assert not second.done()
        await _attesa(s1, p1, ref, 4, 100)
        await s1.commit()
        with pytest.raises(SMTError) as e:
            await asyncio.wait_for(second, 10)
        assert e.value.code == ErrorCode.RISK_LIMIT_EXCEEDED
