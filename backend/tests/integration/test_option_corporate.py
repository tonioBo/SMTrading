"""Corporate actions and options (spec opzioni §3, §6): a split never touches an option
position (the broker adjusts the contract); a split of an underlying with open options
warns and marks its contracts adjusted, so opens on them are refused until refreshed."""

import uuid
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from smtrading.common.errors import ErrorCode
from smtrading.corporate.actions import run_corporate_actions
from smtrading.engine.models import OrderSide, OrderType
from smtrading.engine.quotesource import FakeQuoteSource
from smtrading.instruments.models import AssetClass, Instrument, InstrumentSource
from smtrading.ledger.models import AccountKind, JournalType
from smtrading.ledger.service import LineSpec, get_or_create_account, post_journal
from smtrading.marketdata.types import CalendarEvent
from smtrading.options import switch
from smtrading.options.models import OptionContract
from smtrading.portfolios.models import Portfolio
from smtrading.portfolios.service import create_portfolio
from smtrading.positions.models import Position
from smtrading.risk.checks import pre_trade_check
from smtrading.risk.models import Notification, RiskProfile
from smtrading.seed import run_seed

D = Decimal
OCC = "AAPL270115C00200000"
DAY = date(2026, 12, 9)


class _Qs(FakeQuoteSource):
    def __init__(self):
        super().__init__()
        self.asked: list[str] = []

    async def get_calendar(self, symbols, start, end):
        self.asked += symbols
        return await super().get_calendar(symbols, start, end)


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
    q = _Qs()
    q.set_fx("EUR", "USD", D("1.25"))
    q.set_quote("AAPL", D("219.90"), D("220.10"), D("220.00"))
    q.set_quote(OCC, D("1.40"), D("1.50"), None)
    q.set_calendar([CalendarEvent("AAPL", "split", DAY, {"ratio": "4"}),
                    CalendarEvent(OCC, "split", DAY, {"ratio": "4"})])
    return q


async def _portfolio(session, qty=100):
    prof = RiskProfile(name=f"C-{uuid.uuid4().hex[:6]}", options_enabled=True)
    session.add(prof)
    p = await create_portfolio(session, name=f"C-{uuid.uuid4().hex[:8]}", initial_cash=D(10000))
    await session.flush()
    p.risk_profile_id, p.options_enabled = prof.id, True
    acct = await get_or_create_account(session, portfolio_id=p.id, asset=OCC,
                                       kind=AccountKind.position)
    eq = await get_or_create_account(session, portfolio_id=None, asset=OCC,
                                     kind=AccountKind.system_equity)
    await post_journal(session, type=JournalType.TRADE,
                       lines=[LineSpec(acct.id, D(qty)), LineSpec(eq.id, D(-qty))],
                       author_type="system", author_id=None)
    session.add(Position(portfolio_id=p.id, symbol=OCC, qty=D(qty), avg_price=D("1.2")))
    pid = p.id
    await session.commit()
    return pid


async def test_split_does_not_touch_options(db_session, seeded, qs):
    pid = await _portfolio(db_session)
    await run_corporate_actions(db_session, qs, DAY)
    pos = await db_session.scalar(select(Position).where(Position.portfolio_id == pid,
                                                         Position.symbol == OCC)
                                  .execution_options(populate_existing=True))
    assert pos.qty == D(100) and pos.avg_price == D("1.2")
    assert OCC not in qs.asked and "AAPL" in qs.asked  # the underlying is asked, not the OCC


async def test_split_with_open_option_notifies(db_session, seeded, qs):
    pid = await _portfolio(db_session)
    await run_corporate_actions(db_session, qs, DAY)
    n = await db_session.scalar(select(Notification).where(
        Notification.portfolio_id == pid, Notification.kind == "option_corporate_action"))
    assert n is not None and n.payload["underlying"] == "AAPL"
    assert n.payload["symbols"] == [OCC]


async def test_adjusted_contract_refuses_open(db_session, seeded, qs):
    pid = await _portfolio(db_session)
    await run_corporate_actions(db_session, qs, DAY)
    contract = await db_session.get(OptionContract, OCC, populate_existing=True)
    assert contract.standard is False
    res = await pre_trade_check(
        db_session, qs, portfolio=await db_session.get(Portfolio, pid), instrument=await db_session.get(Instrument, OCC),
        side=OrderSide.buy, qty=D(100), notional=None, order_type=OrderType.limit,
        limit_price=D("1.50"), stop_price=None)
    assert res.ok is False and res.code == ErrorCode.OPTION_RULE
    assert res.details["rule"] == "not_standard"


async def test_refresh_job_makes_no_call_when_off(db_session, seeded):
    from smtrading.options.contracts import REFRESH_JOB, run_contracts_refresh
    from smtrading.risk.models import JobRun

    class _NoHttp:
        async def get(self, *a, **kw):  # pragma: no cover - must not be called
            raise AssertionError("no call with the switch off")

    await switch.set_options_switch(db_session, on=False, actor="t")
    assert await run_contracts_refresh(db_session, _NoHttp(), DAY) == 0
    assert await db_session.scalar(select(JobRun.key).where(JobRun.job == REFRESH_JOB)) == (
        DAY.isoformat())
