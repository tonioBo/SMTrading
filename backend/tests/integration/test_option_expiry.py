"""Simulated option expiry (spec opzioni §6): close before expiry at the bid, settle at
expiry (worthless, exercised, cash-settled), with the switch off too, with catch-up."""

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import select

from smtrading.engine.models import Order, OrderSide, OrderType
from smtrading.engine.quotesource import FakeQuoteSource
from smtrading.instruments.models import AssetClass, Instrument, InstrumentSource
from smtrading.ledger.models import AccountKind, JournalType
from smtrading.ledger.service import LineSpec, get_or_create_account, post_journal
from smtrading.options import expiry, switch
from smtrading.options.models import OptionContract, OptionEvent
from smtrading.portfolios.service import create_portfolio
from smtrading.positions.models import Position
from smtrading.risk.models import RiskProfile
from smtrading.seed import run_seed

D = Decimal
EXP = date(2026, 12, 18)  # Friday
CALL = "AAPL261218C00200000"
PUT = "AAPL261218P00200000"
OTM = "AAPL261218C00250000"


@pytest.fixture(autouse=True)
def _switch_cache():
    switch.invalidate_options_switch()
    yield
    switch.invalidate_options_switch()


@pytest.fixture
async def seeded(db_session):
    await run_seed(db_session)
    for sym, right, k in ((CALL, "call", 200), (PUT, "put", 200), (OTM, "call", 250)):
        db_session.add(Instrument(
            symbol=sym, name=sym, asset_class=AssetClass.us_option, market="NASDAQ",
            currency="USD", lot_size=D(100), tick_size=D("0.01"), shortable=False,
            active=True, provider_symbols={}, source=InstrumentSource.auto))
        await db_session.flush()
        db_session.add(OptionContract(
            symbol=sym, underlying="AAPL", root="AAPL", expiry=EXP, strike=D(k), right=right,
            style="american", multiplier=100, standard=True, penny=True, tradable=True))
    await db_session.flush()
    await switch.set_options_switch(db_session, on=True, actor="t")


@pytest.fixture
def qs():
    q = FakeQuoteSource()
    q.set_fx("EUR", "USD", D("1.25"))
    q.set_quote("AAPL", D("219.90"), D("220.10"), D("220.00"))
    for sym in (CALL, PUT, OTM):
        q.set_quote(sym, D("19.80"), D("20.20"), None)
    return q


async def _book(session, pid, asset, kind, qty):
    acct = await get_or_create_account(session, portfolio_id=pid, asset=asset, kind=kind)
    eq = await get_or_create_account(session, portfolio_id=None, asset=asset,
                                     kind=AccountKind.system_equity)
    await post_journal(session, type=JournalType.TRADE,
                       lines=[LineSpec(acct.id, D(qty)), LineSpec(eq.id, D(-qty))],
                       author_type="system", author_id=None)


async def _portfolio(session, holdings, usd=0):
    prof = RiskProfile(name=f"E-{uuid.uuid4().hex[:6]}", options_enabled=True)
    session.add(prof)
    p = await create_portfolio(session, name=f"E-{uuid.uuid4().hex[:8]}", initial_cash=D(10000))
    await session.flush()
    p.risk_profile_id, p.options_enabled = prof.id, True
    if usd:
        await _book(session, p.id, "USD", AccountKind.cash, usd)
    for sym, qty, avg in holdings:
        await _book(session, p.id, sym, AccountKind.position, qty)
        session.add(Position(portfolio_id=p.id, symbol=sym, qty=D(qty), avg_price=D(avg)))
    await session.flush()
    return p


async def _qty(session, pid, sym):
    pos = await session.scalar(select(Position).where(Position.portfolio_id == pid,
                                                      Position.symbol == sym)
                               .execution_options(populate_existing=True))
    return None if pos is None else pos.qty


async def _event(session, pid, sym):
    return await session.scalar(select(OptionEvent).where(OptionEvent.portfolio_id == pid,
                                                          OptionEvent.symbol == sym))


THU_1530 = datetime(2026, 12, 17, 20, 30, tzinfo=UTC)  # 15:30 New York, the day before


async def test_close_before_expiry_sends_limit_at_bid(db_session, seeded, qs):
    p = await _portfolio(db_session, [(CALL, 100, "5")])
    assert await expiry.close_before_expiry(db_session, qs, THU_1530) == 1
    o = await db_session.scalar(select(Order).where(Order.portfolio_id == p.id))
    assert (o.side, o.type, o.limit_price, o.qty, o.source) == (
        OrderSide.sell, OrderType.limit, D("19.80"), D(100), "system")
    # before 15:00 nothing
    p2 = await _portfolio(db_session, [(PUT, 100, "1")])
    early = datetime(2026, 12, 17, 18, 0, tzinfo=UTC)
    await expiry.close_before_expiry(db_session, qs, early)
    assert await db_session.scalar(select(Order).where(Order.portfolio_id == p2.id)) is None


async def test_no_duplicate_close_orders(db_session, seeded, qs):
    p = await _portfolio(db_session, [(CALL, 100, "5")])
    assert await expiry.close_before_expiry(db_session, qs, THU_1530) == 1
    assert await expiry.close_before_expiry(db_session, qs, THU_1530) == 0
    orders = (await db_session.scalars(select(Order).where(Order.portfolio_id == p.id))).all()
    assert len(orders) == 1


async def test_expire_otm_to_zero(db_session, seeded, qs):
    p = await _portfolio(db_session, [(OTM, 200, "1")])
    assert await expiry.settle_expired(db_session, qs, EXP) == 1
    assert await _qty(db_session, p.id, OTM) == 0
    assert (await _event(db_session, p.id, OTM)).kind == "expire"
    assert (await db_session.get(Instrument, OTM)).active is False


async def test_exercise_call_with_cash_buys_shares(db_session, seeded, qs):
    p = await _portfolio(db_session, [(CALL, 100, "5")], usd=30000)
    await expiry.settle_expired(db_session, qs, EXP)
    assert await _qty(db_session, p.id, CALL) == 0
    assert await _qty(db_session, p.id, "AAPL") == D(100)
    assert (await _event(db_session, p.id, CALL)).kind == "exercise"


async def test_call_without_cash_settles_intrinsic_with_note(db_session, seeded, qs):
    p = await _portfolio(db_session, [(CALL, 100, "5")])
    await expiry.settle_expired(db_session, qs, EXP)
    ev = await _event(db_session, p.id, CALL)
    assert ev.kind == "cash_settle" and "intrinseco" in ev.note
    assert await _qty(db_session, p.id, "AAPL") is None
    pos = await db_session.scalar(select(Position).where(Position.portfolio_id == p.id,
                                                         Position.symbol == CALL))
    assert pos.qty == 0


async def test_put_with_shares_sells_them(db_session, seeded, qs):
    qs.set_quote("AAPL", D("179.90"), D("180.10"), D("180.00"))
    p = await _portfolio(db_session, [(PUT, 100, "3"), ("AAPL", 100, "190")])
    await expiry.settle_expired(db_session, qs, EXP)
    assert (await _event(db_session, p.id, PUT)).kind == "exercise"
    assert await _qty(db_session, p.id, "AAPL") == 0


async def test_expiry_runs_with_switch_off(db_session, seeded, qs):
    p = await _portfolio(db_session, [(OTM, 100, "1")])
    await switch.set_options_switch(db_session, on=False, actor="t")
    assert await expiry.settle_expired(db_session, qs, EXP) == 1
    assert await _qty(db_session, p.id, OTM) == 0


async def test_expiry_catch_up_after_restart(db_session, seeded, qs):
    p = await _portfolio(db_session, [(OTM, 100, "1")])
    # the job of the 18th never ran: the run of the 21st settles it
    assert await expiry.settle_expired(db_session, qs, date(2026, 12, 21)) == 1
    assert await _qty(db_session, p.id, OTM) == 0
    assert await expiry.settle_expired(db_session, qs, date(2026, 12, 21)) == 0


async def test_early_close_calendar_day(db_session, seeded, qs):
    # 24/12/2026: NASDAQ closes at 13:00 New York; the close goes out from 12:00
    exp = date(2026, 12, 24)
    sym = "AAPL261224C00200000"
    db_session.add(Instrument(
        symbol=sym, name=sym, asset_class=AssetClass.us_option, market="NASDAQ",
        currency="USD", lot_size=D(100), tick_size=D("0.01"), shortable=False, active=True,
        provider_symbols={}, source=InstrumentSource.auto))
    await db_session.flush()
    db_session.add(OptionContract(symbol=sym, underlying="AAPL", root="AAPL", expiry=exp,
                                  strike=D(200), right="call", style="american",
                                  multiplier=100, standard=True, penny=True, tradable=True))
    qs.set_quote(sym, D("19.80"), D("20.20"), None)
    prof = await db_session.scalar(select(RiskProfile).limit(1))
    assert prof is not None
    p = await _portfolio(db_session, [(sym, 100, "5")])
    noon = datetime(2026, 12, 24, 17, 15, tzinfo=UTC)  # 12:15 New York
    assert await expiry.close_before_expiry(db_session, qs, noon) == 1
    assert await db_session.scalar(select(Order).where(Order.portfolio_id == p.id))


async def test_daily_job_marks_the_day(db_session, seeded, qs):
    from smtrading.risk.models import JobRun

    await _portfolio(db_session, [(OTM, 100, "1")])
    assert await expiry.run_option_expiry(db_session, qs, EXP) == 1
    keys = list(await db_session.scalars(select(JobRun.key).where(JobRun.job == expiry.EXPIRY_JOB)))
    assert keys == [EXP.isoformat()]


async def test_option_events_reach_telegram(db_session, seeded, qs):
    from smtrading.telegram.models import TelegramOutbox

    p = await _portfolio(db_session, [(CALL, 200, "5")])
    assert await expiry.close_before_expiry(db_session, qs, THU_1530) == 1
    p2 = await _portfolio(db_session, [(OTM, 100, "1")])
    assert await expiry.settle_expired(db_session, qs, EXP) == 1
    # owner 14/12: a portfolio without real money says SIMULATO first
    texts = [t.removeprefix("🧪 SIMULATO · ") for t in await db_session.scalars(select(TelegramOutbox.text))
             if t.startswith("🧪 SIMULATO · ")]
    assert all(t.startswith((p.name, p2.name)) for t in texts) and texts, texts
    assert any("2 contr. AAPL call 200" in t and "in chiusura prima della scadenza" in t
               for t in texts), texts
    assert any("scaduta senza valore" in t for t in texts), texts


async def test_unfilled_close_is_sent_again_next_day(db_session, seeded, qs, monkeypatch):
    """Yesterday's close-before-expiry did not fill (expired at the close): on expiry day a
    new close is sent, the position closes, one event per order sent."""
    from smtrading.engine import service
    from smtrading.engine.models import OrderStatus

    p = await _portfolio(db_session, [(CALL, 100, "5")])
    real = service.place_order
    after_close = datetime(2026, 12, 17, 22, 0, tzinfo=UTC)  # 17:00 New York: it rests

    async def resting(session, qs_, req, *, now=None, redis=None):
        return await real(session, qs_, req, now=after_close, redis=redis)

    monkeypatch.setattr(service, "place_order", resting)
    assert await expiry.close_before_expiry(db_session, qs, THU_1530) == 1
    monkeypatch.setattr(service, "place_order", real)
    old = await db_session.scalar(select(Order).where(Order.portfolio_id == p.id))
    assert old.status != OrderStatus.filled
    old.status = OrderStatus.expired  # unfilled at Thursday's close
    await db_session.flush()
    fri_1530 = datetime(2026, 12, 18, 20, 30, tzinfo=UTC)
    qs.set_quote(CALL, D("19.70"), D("20.10"), None, ts=fri_1530)
    assert await expiry.close_before_expiry(db_session, qs, fri_1530) == 1
    assert await _qty(db_session, p.id, CALL) == 0
    assert await expiry.close_before_expiry(db_session, qs, fri_1530) == 0
    events = (await db_session.scalars(select(OptionEvent).where(
        OptionEvent.portfolio_id == p.id))).all()
    assert len(events) == 2


async def test_catch_up_settles_at_the_expiry_day_close(db_session, seeded):
    """Minor 2: a missed expiry run caught up later settles at the underlying's close of
    the expiry day (daily bar), not at today's price."""
    from smtrading.engine.quotesource import FakeMarketData
    from smtrading.marketdata.types import Bar

    md = FakeMarketData()
    md.set_fx("EUR", "USD", D("1.25"))
    md.set_quote("AAPL", D("259.90"), D("260.10"), D("260.00"))  # Monday 21st
    md.set_bars("AAPL", [
        Bar(datetime(2026, 12, 17, 5, tzinfo=UTC), D(200), D(220), D(199), D(205), D(1)),
        Bar(datetime(2026, 12, 18, 5, tzinfo=UTC), D(205), D(215), D(204), D(210), D(1)),
    ])
    p = await _portfolio(db_session, [(CALL, 100, "5")])
    monday = datetime(2026, 12, 21, 22, 0, tzinfo=UTC)
    assert await expiry.settle_expired(db_session, md, date(2026, 12, 21), now=monday) == 1
    ev = await _event(db_session, p.id, CALL)
    assert ev.kind == "cash_settle" and ev.underlying_price == D(210)


async def test_catch_up_without_bars_uses_the_current_price(db_session, seeded, qs):
    p = await _portfolio(db_session, [(CALL, 100, "5")])
    monday = datetime(2026, 12, 21, 22, 0, tzinfo=UTC)
    assert await expiry.settle_expired(db_session, qs, date(2026, 12, 21), now=monday) == 1
    assert (await _event(db_session, p.id, CALL)).underlying_price == D("220.00")
