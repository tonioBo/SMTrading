"""`us_option` is never implied by an empty class list; listing it is not enough either
(spec opzioni §1)."""

import uuid
from decimal import Decimal

import pytest

from smtrading.common.errors import ErrorCode
from smtrading.engine.models import OrderSide, OrderType
from smtrading.engine.quotesource import FakeQuoteSource
from smtrading.instruments.models import AssetClass, Instrument, InstrumentSource
from smtrading.options import switch
from smtrading.portfolios.service import create_portfolio
from smtrading.risk.checks import pre_trade_check
from smtrading.risk.models import RiskProfile
from smtrading.seed import run_seed

D = Decimal
OCC = "AAPL270115C00200000"


@pytest.fixture(autouse=True)
def _switch_cache():
    switch.invalidate_options_switch()
    yield
    switch.invalidate_options_switch()


@pytest.fixture
async def seeded(db_session):
    await run_seed(db_session)
    db_session.add(Instrument(
        symbol=OCC, name="AAPL call 200 · 15/01/2027", asset_class=AssetClass.us_option,
        market="NASDAQ", currency="USD", lot_size=D(100), tick_size=D("0.01"),
        shortable=False, active=True, provider_symbols={}, source=InstrumentSource.auto))
    await db_session.flush()


@pytest.fixture
def qs():
    q = FakeQuoteSource()
    q.set_fx("EUR", "USD", D("1.25"))
    q.set_quote("AAPL", D("199.90"), D("200.00"), D("199.95"))
    q.set_quote(OCC, D("2.30"), D("2.40"), D("2.35"))
    return q


async def _portfolio(session, profile: RiskProfile, *, options_enabled=False):
    p = await create_portfolio(session, name=f"O-{uuid.uuid4().hex[:8]}", initial_cash=D(10000))
    session.add(profile)
    await session.flush()
    p.risk_profile_id = profile.id
    p.options_enabled = options_enabled
    await session.flush()
    return p


async def _buy(session, qs, p, symbol=OCC, qty=None):
    qty = D(100) if qty is None else qty
    return await pre_trade_check(
        session, qs, portfolio=p, instrument=await session.get(Instrument, symbol),
        side=OrderSide.buy, qty=qty, notional=None, order_type=OrderType.limit,
        limit_price=D("2.40") if symbol == OCC else D("200"), stop_price=None)


async def test_empty_allowed_classes_does_not_admit_options(db_session, seeded, qs):
    p = await _portfolio(db_session, RiskProfile(name=f"E-{uuid.uuid4().hex[:6]}",
                                                 allowed_asset_classes=[]))
    res = await _buy(db_session, qs, p)
    assert res.ok is False and res.code == ErrorCode.SYMBOL_NOT_ALLOWED
    assert res.message == "opzioni non attive"
    assert (await _buy(db_session, qs, p, "AAPL", D(1))).ok  # stocks unchanged


async def test_listing_us_option_without_switches_refused(db_session, seeded, qs):
    p = await _portfolio(db_session, RiskProfile(name=f"L-{uuid.uuid4().hex[:6]}",
                                                 allowed_asset_classes=["us_option"]))
    res = await _buy(db_session, qs, p)
    assert res.ok is False and res.message == "opzioni non attive"
    await switch.set_options_switch(db_session, on=True, actor="test")
    res = await _buy(db_session, qs, p)
    assert res.ok is False and res.message == "il profilo non ammette opzioni"
    prof = await db_session.get(RiskProfile, p.risk_profile_id)
    prof.options_enabled = True
    await db_session.flush()
    res = await _buy(db_session, qs, p)
    assert res.ok is False and res.message == "il portafoglio non ammette opzioni"


async def test_all_switches_on_passes_the_whitelist(db_session, seeded, qs):
    await switch.set_options_switch(db_session, on=True, actor="test")
    p = await _portfolio(db_session, RiskProfile(name=f"A-{uuid.uuid4().hex[:6]}",
                                                 options_enabled=True), options_enabled=True)
    res = await _buy(db_session, qs, p)
    assert res.code != ErrorCode.SYMBOL_NOT_ALLOWED, res.message
