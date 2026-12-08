"""Option valuation and staleness (spec opzioni §7): marked at mid or bid, a stale option
blocks only option orders."""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from smtrading.common.errors import ErrorCode
from smtrading.engine.models import OrderSide, OrderType
from smtrading.engine.quotesource import FakeQuoteSource
from smtrading.instruments import market_hours
from smtrading.instruments.models import AssetClass, Instrument, InstrumentSource
from smtrading.ledger.models import AccountKind, JournalType
from smtrading.ledger.service import LineSpec, get_or_create_account, post_journal
from smtrading.options import switch
from smtrading.options.models import OptionContract
from smtrading.portfolios.service import create_portfolio
from smtrading.positions.models import Position
from smtrading.risk.checks import pre_trade_check
from smtrading.risk.models import RiskProfile
from smtrading.seed import run_seed
from smtrading.valuation.service import value_portfolio

D = Decimal
OCC = "AAPL270115C00200000"
OCC2 = "AAPL270115C00210000"


@pytest.fixture(autouse=True)
def _switch_cache():
    switch.invalidate_options_switch()
    yield
    switch.invalidate_options_switch()


@pytest.fixture
async def seeded(db_session):
    await run_seed(db_session)
    for sym, k in ((OCC, 200), (OCC2, 210)):
        db_session.add(Instrument(
            symbol=sym, name=sym, asset_class=AssetClass.us_option, market="NASDAQ",
            currency="USD", lot_size=D(100), tick_size=D("0.01"), shortable=False,
            active=True, provider_symbols={}, source=InstrumentSource.auto))
        await db_session.flush()
        db_session.add(OptionContract(
            symbol=sym, underlying="AAPL", root="AAPL", expiry=datetime(2027, 1, 15).date(),
            strike=D(k), right="call", style="american", multiplier=100, standard=True,
            penny=True, tradable=True))
    await db_session.flush()
    await switch.set_options_switch(db_session, on=True, actor="t")


async def _book(session, pid, kind, asset, qty):
    acct = await get_or_create_account(session, portfolio_id=pid, asset=asset, kind=kind)
    eq = await get_or_create_account(session, portfolio_id=None, asset=asset,
                                     kind=AccountKind.system_equity)
    await post_journal(session, type=JournalType.TRADE,
                       lines=[LineSpec(acct.id, qty), LineSpec(eq.id, qty.copy_negate())],
                       author_type="system", author_id=None, allow_negative=frozenset({kind}))


async def _portfolio(session):
    prof = RiskProfile(name=f"V-{uuid.uuid4().hex[:6]}", options_enabled=True)
    session.add(prof)
    p = await create_portfolio(session, name=f"V-{uuid.uuid4().hex[:8]}", initial_cash=D(10000))
    await session.flush()
    p.risk_profile_id, p.options_enabled = prof.id, True
    for sym, qty, avg in ((OCC, D(100), D("2.00")), ("AAPL", D(5), D(190))):
        await _book(session, p.id, AccountKind.position, sym, qty)
        session.add(Position(portfolio_id=p.id, symbol=sym, qty=qty, avg_price=avg))
    await session.flush()
    return p


def _qs(option_age_s=0, bid="2.30", ask="2.40"):
    q = FakeQuoteSource()
    q.set_fx("EUR", "USD", D("1.25"))
    q.set_quote("AAPL", D("219.90"), D("220.10"), D("220.00"))
    ts = datetime.now(UTC) - timedelta(seconds=option_age_s)
    q.set_quote(OCC, None if bid is None else D(bid), D(ask), None, ts=ts)
    q.set_quote(OCC2, D("1.10"), D("1.20"), None)
    return q


@pytest.fixture
def market_open(monkeypatch):
    monkeypatch.setattr(market_hours, "market_status",
                        lambda m, at: market_hours.MarketStatus(m, True, None, None))


async def test_option_marked_at_mid_or_bid(db_session, seeded):
    p = await _portfolio(db_session)
    v = await value_portfolio(db_session, _qs(), p.id)
    pos = {x.symbol: x for x in v.positions}
    assert pos[OCC].mark == D("2.35") and pos[OCC].market_value == D("235")
    v = await value_portfolio(db_session, _qs(bid="1.00", ask="2.00"), p.id)
    assert {x.symbol: x for x in v.positions}[OCC].mark == D("1.00")
    # no bid: intrinsic value from the underlying (220 - 200 = 20), never above the ask
    v = await value_portfolio(db_session, _qs(bid=None, ask="25"), p.id)
    assert {x.symbol: x for x in v.positions}[OCC].mark == D("20.00")


async def test_stale_option_quote_does_not_block_equity_order(db_session, seeded, market_open):
    p = await _portfolio(db_session)
    qs = _qs(option_age_s=1000)
    v = await value_portfolio(db_session, qs, p.id)
    assert v.stale_option_symbols == [OCC]
    res = await pre_trade_check(
        db_session, qs, portfolio=p, instrument=await db_session.get(Instrument, "AAPL"),
        side=OrderSide.buy, qty=D(1), notional=None, order_type=OrderType.limit,
        limit_price=D("220.10"), stop_price=None)
    assert res.ok, res.message


async def test_stale_option_quote_blocks_option_open(db_session, seeded, market_open):
    p = await _portfolio(db_session)
    qs = _qs(option_age_s=1000)
    res = await pre_trade_check(
        db_session, qs, portfolio=p, instrument=await db_session.get(Instrument, OCC2),
        side=OrderSide.buy, qty=D(100), notional=None, order_type=OrderType.limit,
        limit_price=D("1.20"), stop_price=None)
    assert res.ok is False and res.code == ErrorCode.PROVIDER_UNAVAILABLE
    assert OCC in res.message


async def test_option_without_any_quote_is_marked_at_intrinsic_and_flagged(
        db_session, seeded, market_open):
    """Minor 3: an option with no quote and nothing cached does not stop the valuation
    (nor stock orders): a long is marked at its intrinsic value, flagged stale, and only
    option orders are blocked."""
    p = await _portfolio(db_session)
    qs = _qs()
    del qs._quotes[OCC]
    v = await value_portfolio(db_session, qs, p.id)
    pos = {x.symbol: x for x in v.positions}
    assert pos[OCC].mark == D(20) and pos[OCC].stale is True  # 220 - 200
    assert v.stale_option_symbols == [OCC]
    res = await pre_trade_check(
        db_session, qs, portfolio=p, instrument=await db_session.get(Instrument, "AAPL"),
        side=OrderSide.buy, qty=D(1), notional=None, order_type=OrderType.limit,
        limit_price=D("220.10"), stop_price=None)
    assert res.ok, res.message
