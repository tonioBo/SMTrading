"""US cash account (T+1): a real buy is paid with settled cash only (risk.settlement).

04/12, REA (Alpaca real, cash account): 105 $, bought 15 $ of SPY and sold it back the
same morning; Alpaca reported 104.98 $ available right after the sale, the proceeds
included, though they settle on Monday 07/12. Buying with them and selling before they
settle would be a good-faith violation: the buy is refused until they settle.
"""

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.brokers.models import BrokerLink
from smtrading.common.db import make_engine
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.engine.models import Fill, OrderSide, OrderType
from smtrading.engine.quotesource import FakeQuoteSource
from smtrading.engine.service import PlaceOrderRequest, place_order
from smtrading.instruments.models import Instrument
from smtrading.portfolios.models import Portfolio
from smtrading.portfolios.service import create_portfolio
from smtrading.risk.live_checks import live_pre_trade
from smtrading.risk.settlement import settlement_date, unsettled_proceeds
from smtrading.seed import run_seed

D = Decimal
SOLD_AT = datetime(2026, 12, 4, 14, 45, tzinfo=UTC)  # Friday 09:45 in New York
FRIDAY = datetime(2026, 12, 4, 16, 0, tzinfo=UTC)
MONDAY = datetime(2026, 12, 7, 15, 0, tzinfo=UTC)
PRICE = D("734.75")


def test_settlement_date_is_the_next_bank_business_day():
    assert settlement_date(date(2026, 12, 4)) == date(2026, 12, 7)  # Friday -> Monday
    assert settlement_date(date(2026, 11, 25)) == date(2026, 11, 27)  # Thanksgiving
    assert settlement_date(date(2026, 12, 24)) == date(2026, 12, 28)  # Christmas
    # Columbus Day and Veterans Day: NYSE open, banks closed, no settlement
    assert settlement_date(date(2026, 10, 9)) == date(2026, 10, 13)
    assert settlement_date(date(2026, 11, 10)) == date(2026, 11, 12)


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
def qs():
    q = FakeQuoteSource()
    q.set_fx("EUR", "USD", D("1.25"))
    q.set_quote("SPY", PRICE - D("0.01"), PRICE, PRICE)
    return q


async def _rea(maker, qs, kind: str = "alpaca_live") -> uuid.UUID:
    """A USD portfolio of 105 $ that bought and sold 0.020401 SPY on Friday morning
    (on the simulator, then linked to a real link of `kind`)."""
    async with maker() as s:
        p = await create_portfolio(s, name=f"REA-{uuid.uuid4().hex[:8]}",
                                   initial_cash=D(105), base_currency="USD")
        await s.commit()
    for side in (OrderSide.buy, OrderSide.sell):
        async with maker() as s:
            await place_order(s, qs, PlaceOrderRequest(
                portfolio_id=p.id, symbol="SPY", side=side, type=OrderType.market,
                qty=D("0.020401")), now=SOLD_AT)
            await s.commit()
    async with maker() as s:
        await s.execute(update(Fill).where(Fill.portfolio_id == p.id)
                        .values(created_at=SOLD_AT))
        link = BrokerLink(name=f"L-{uuid.uuid4().hex[:8]}", kind=kind, live_state="armed")
        s.add(link)
        await s.flush()
        (await s.get(Portfolio, p.id)).broker_link_id = link.id
        await s.commit()
    return p.id


async def _buy(maker, qs, pid, value: Decimal, now: datetime) -> None:
    async with maker() as s:
        portfolio = await s.get(Portfolio, pid)
        await live_pre_trade(
            s, qs, portfolio=portfolio, link=await s.get(BrokerLink, portfolio.broker_link_id),
            instrument=await s.get(Instrument, "SPY"), side=OrderSide.buy, qty=None,
            notional=value, est_value=value, est_fees=D(0), reduce_only=False,
            live_flatten=False, now=now)


async def test_a_buy_waits_for_the_sale_proceeds_to_settle(maker, qs):
    pid = await _rea(maker, qs)
    async with maker() as s:
        portfolio = await s.get(Portfolio, pid)
        unsettled, settles = await unsettled_proceeds(s, qs, portfolio, FRIDAY)
        sale = await s.scalar(select(Fill).where(Fill.portfolio_id == pid,
                                                 Fill.side == OrderSide.sell))
    assert settles == date(2026, 12, 7)
    assert unsettled == sale.qty * sale.price - sale.fee_amount  # net of the fill's fee
    # 105 $ of cash, 14.99 not settled: about 90 $ usable (2 % margin on the estimate)
    await _buy(maker, qs, pid, D(85), FRIDAY)
    with pytest.raises(SMTError) as e:
        await _buy(maker, qs, pid, D(100), FRIDAY)
    assert e.value.code == ErrorCode.LIVE_CASH_LIMIT
    assert "vendite non ancora regolate, disponibili dal 07/12" in e.value.message
    assert "violazioni di buona fede" in e.value.message
    assert e.value.details["settles_on"] == "2026-12-07"
    await _buy(maker, qs, pid, D(100), MONDAY)  # settled: all of it again


async def test_the_proceeds_settle_once_and_crypto_or_paper_never_wait(maker, qs):
    pid = await _rea(maker, qs)
    async with maker() as s:
        portfolio = await s.get(Portfolio, pid)
        assert (await unsettled_proceeds(s, qs, portfolio, MONDAY))[1] is None
        assert (await unsettled_proceeds(
            s, qs, portfolio, SOLD_AT - timedelta(days=30)))[1] is None  # not sold yet
    # a real link that does not settle T+1 (eToro real): nothing is held back
    pid = await _rea(maker, qs, kind="etoro_live")
    await _buy(maker, qs, pid, D(100), FRIDAY)
