# ruff: noqa: C408
"""Simulated option fills (spec opzioni §5): limits on the book's own side, regular session
only, day orders expire at the close, «prezzo indicativo» on the indicative feed, the
ledger in share-equivalents (1 contract = 100 × premium)."""

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.common.db import make_engine
from smtrading.engine.models import Fill, Order, OrderSide, OrderStatus, OrderType, TimeInForce
from smtrading.engine.processor import OrderProcessor
from smtrading.engine.quotesource import FakeQuoteSource
from smtrading.engine.service import PlaceOrderRequest, place_order
from smtrading.instruments.models import AssetClass, Instrument, InstrumentSource
from smtrading.ledger.models import Journal
from smtrading.options import switch
from smtrading.options.models import OptionContract
from smtrading.portfolios.service import create_portfolio, get_cash_balances
from smtrading.positions.models import Position
from smtrading.risk.models import RiskProfile
from smtrading.seed import run_seed

D = Decimal
OCC = "AAPL270115C00200000"
PUT = "AAPL270115P00250000"
NOW = datetime(2026, 12, 9, 16, 0, tzinfo=UTC)  # Wednesday 11:00 in New York


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture(autouse=True)
def _switch_cache():
    switch.invalidate_options_switch()
    yield
    switch.invalidate_options_switch()


@pytest.fixture
async def maker(fresh_db):
    engine = make_engine(fresh_db)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    async with sm() as s:
        await run_seed(s)
        s.add(Instrument(symbol=OCC, name=OCC, asset_class=AssetClass.us_option, market="NASDAQ",
                         currency="USD", lot_size=D(100), tick_size=D("0.01"), shortable=False,
                         active=True, provider_symbols={}, source=InstrumentSource.auto))
        await s.flush()
        s.add(OptionContract(symbol=OCC, underlying="AAPL", root="AAPL", expiry=date(2027, 1, 15),
                             strike=D(200), right="call", style="american", multiplier=100,
                             standard=True, penny=True, tradable=True))
        s.add(Instrument(symbol=PUT, name=PUT, asset_class=AssetClass.us_option, market="NASDAQ",
                         currency="USD", lot_size=D(100), tick_size=D("0.01"), shortable=False,
                         active=True, provider_symbols={}, source=InstrumentSource.auto))
        await s.flush()
        s.add(OptionContract(symbol=PUT, underlying="AAPL", root="AAPL", expiry=date(2027, 1, 15),
                             strike=D(250), right="put", style="american", multiplier=100,
                             standard=True, penny=True, tradable=True))
        await switch.set_options_switch(s, on=True, actor="t")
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
    q.set_quote("AAPL", D("219.90"), D("220.10"), D("220.00"), ts=NOW)
    q.set_quote(OCC, D("2.30"), D("2.40"), None, ts=NOW, provider="alpaca_options")
    q.set_quote(PUT, D("30.00"), D("30.20"), None, ts=NOW, provider="alpaca_options")
    return q


async def _portfolio(maker, cash=10000):
    async with maker() as s:
        prof = RiskProfile(name=f"F-{uuid.uuid4().hex[:6]}", options_enabled=True,
                           options_max_pct=D(50), options_max_premium_trade_eur=D(5000))
        s.add(prof)
        p = await create_portfolio(s, name=f"F-{uuid.uuid4().hex[:8]}", initial_cash=D(cash))
        await s.flush()
        p.risk_profile_id, p.options_enabled = prof.id, True
        await s.commit()
        return p.id


async def _place(maker, qs, pid, now=NOW, **kw):
    base = dict(portfolio_id=pid, symbol=OCC, side=OrderSide.buy, type=OrderType.limit,
                tif=TimeInForce.day, qty=D(100), limit_price=D("2.20"), source="admin")
    async with maker() as s:
        o = await place_order(s, qs, PlaceOrderRequest(**{**base, **kw}), now=now)
        await s.commit()
        return o.id


def _fresh_aapl(qs):
    """A market order placed while the market is open (at NOW) checks its quote's age
    against the wall clock (risk.checks), not the order's `now`: the shares' quote is
    stamped now (stamped NOW, it is stale two minutes after 09/12 16:00 UTC)."""
    qs.set_quote("AAPL", D("219.90"), D("220.10"), D("220.00"), ts=datetime.now(UTC))


async def _order(maker, oid) -> Order:
    async with maker() as s:
        return await s.get(Order, oid)


def _tick(qs, bid, ask, ts):
    qs.set_quote(OCC, None if bid is None else D(bid), None if ask is None else D(ask), None,
                 ts=ts, provider="alpaca_options")
    return qs._quotes[OCC]


async def test_limit_buy_fills_at_ask_when_ask_le_limit(maker, redis, qs):
    pid = await _portfolio(maker)
    oid = await _place(maker, qs, pid)
    assert (await _order(maker, oid)).status == OrderStatus.pending
    clock = Clock(NOW + timedelta(seconds=5))
    proc = OrderProcessor(maker, redis, qs, clock=clock)
    # a wide book (normal for options) is still a book: the ask decides
    assert await proc.on_tick(OCC, _tick(qs, "1.50", "2.20", clock.now)) == 1
    o = await _order(maker, oid)
    assert o.status == OrderStatus.filled and o.avg_fill_price == D("2.20")


async def test_limit_buy_waits_without_ask(maker, redis, qs):
    pid = await _portfolio(maker)
    oid = await _place(maker, qs, pid)
    clock = Clock(NOW + timedelta(seconds=5))
    proc = OrderProcessor(maker, redis, qs, clock=clock)
    assert await proc.on_tick(OCC, _tick(qs, "2.00", None, clock.now)) == 0
    assert (await _order(maker, oid)).status == OrderStatus.pending


async def test_sell_to_close_fills_at_bid(maker, redis, qs):
    pid = await _portfolio(maker)
    await _place(maker, qs, pid, limit_price=D("2.40"))  # fills at once on the ask
    oid = await _place(maker, qs, pid, side=OrderSide.sell, limit_price=D("2.50"))
    clock = Clock(NOW + timedelta(seconds=5))
    proc = OrderProcessor(maker, redis, qs, clock=clock)
    assert await proc.on_tick(OCC, _tick(qs, "2.55", "2.70", clock.now)) == 1
    o = await _order(maker, oid)
    assert o.status == OrderStatus.filled and o.avg_fill_price == D("2.55")


async def test_no_fill_outside_regular_session(maker, redis, qs):
    pid = await _portfolio(maker)
    oid = await _place(maker, qs, pid)
    late = datetime(2026, 12, 9, 22, 0, tzinfo=UTC)  # 17:00 in New York
    clock = Clock(late)
    proc = OrderProcessor(maker, redis, qs, clock=clock)
    _tick(qs, "2.00", "2.10", late)
    await proc.sweep()
    o = await _order(maker, oid)
    assert o.status != OrderStatus.filled


async def test_day_order_expires_at_close(maker, redis, qs):
    pid = await _portfolio(maker)
    oid = await _place(maker, qs, pid)
    o = await _order(maker, oid)
    assert o.expires_at == datetime(2026, 12, 9, 21, 0, tzinfo=UTC)  # 16:00 New York


async def test_fill_note_indicative_feed(maker, redis, qs):
    pid = await _portfolio(maker)
    oid = await _place(maker, qs, pid, limit_price=D("2.40"))
    async with maker() as s:
        fill = await s.scalar(select(Fill).where(Fill.order_id == oid))
        journal = await s.get(Journal, fill.journal_id)
    assert journal.reason == "prezzo indicativo"


async def test_ledger_value_is_qty_times_premium(maker, redis, qs):
    pid = await _portfolio(maker)
    qs.set_quote(OCC, D("2.30"), D("2.35"), None, ts=NOW, provider="alpaca_options")
    oid = await _place(maker, qs, pid, limit_price=D("2.35"))
    async with maker() as s:
        fill = await s.scalar(select(Fill).where(Fill.order_id == oid))
        pos = await s.scalar(select(Position).where(Position.portfolio_id == pid))
        cash = await get_cash_balances(s, pid)
    assert (fill.qty, fill.price, pos.qty) == (D(100), D("2.35"), D(100))
    # 235 USD = 188 EUR of premium, plus the fee
    assert D(10000) - cash["EUR"] >= D(188)


async def test_journal_closes_an_option_settled_at_expiry(maker, redis, qs):
    from smtrading.options import expiry
    from smtrading.performance.journal import trade_rows

    pid = await _portfolio(maker)
    await _place(maker, qs, pid, limit_price=D("2.40"))  # fills at once on the ask
    async with maker() as s:
        [row] = [r for r in await trade_rows(s, qs) if r.portfolio_id == pid]
        assert row.outcome == "open"
        assert await expiry.settle_expired(s, qs, date(2027, 1, 15)) >= 1
        await s.commit()
    async with maker() as s:
        [row] = [r for r in await trade_rows(s, qs) if r.portfolio_id == pid]
    assert row.outcome == "win" and row.open_qty == 0
    assert row.exit_reason in ("option_cash_settle", "option_exercise")
    assert row.exit_reason_label in ("Regolata al valore intrinseco", "Esercitata")
    assert row.exit_price == D(20)  # AAPL 220, strike 200
    assert row.closed_at is not None


async def test_report_and_strategies_close_an_option_settled_at_expiry(maker, redis, qs):
    """The Resoconto and the strategy stats see the expiry too (not only the journal): the
    settled option is a closed trade with its P&L, in a period without option fills."""
    from smtrading.options import expiry
    from smtrading.performance.strategies import strategy_performance
    from smtrading.reports.period import _operations

    pid = await _portfolio(maker)
    await _place(maker, qs, pid, limit_price=D("2.40"))
    start = datetime.now(UTC)  # the period starts after the buy: no option fill in it
    async with maker() as s:
        assert await expiry.settle_expired(s, qs, date(2027, 1, 15)) >= 1
        await s.commit()
    async with maker() as s:
        ops = await _operations(s, qs, [pid], {pid: "F"}, start, start + timedelta(days=1))
        rows = [r for r in await strategy_performance(s, qs) if r.portfolio_id == pid]
    assert ops["trades_closed"] == 1
    assert ops["options"]["fills"] == 0 and ops["options"]["realized_pnl_eur"] > 0
    assert rows and rows[0].closed_trades == 1 and rows[0].open_positions == 0


def _rows(rows, pid, symbol):
    return [r for r in rows if r.portfolio_id == pid and r.symbol == symbol]


async def test_exercised_put_sells_the_shares_with_a_fill(maker, redis, qs):
    """I3: the shares an exercise sells are a fill (system order), so the fill-based
    journal closes the shares' trade at the underlying's price, reason «Esercitata»."""
    from smtrading.options import expiry
    from smtrading.performance.journal import trade_rows

    pid = await _portfolio(maker, cash=40000)
    _fresh_aapl(qs)
    await _place(maker, qs, pid, symbol="AAPL", type=OrderType.market, limit_price=None)
    await _place(maker, qs, pid, symbol=PUT, limit_price=D("30.20"))
    async with maker() as s:
        assert await expiry.settle_expired(s, qs, date(2027, 1, 15)) >= 1
        await s.commit()
    async with maker() as s:
        fill = await s.scalar(select(Fill).where(Fill.portfolio_id == pid,
                                                 Fill.symbol == "AAPL",
                                                 Fill.side == OrderSide.sell))
        assert fill is not None and (fill.qty, fill.price) == (D(100), D("220.00"))
        order = await s.get(Order, fill.order_id)
        assert (order.source, order.status, order.filled_qty) == (
            "system", OrderStatus.filled, D(100))
        rows = await trade_rows(s, qs)
    [shares] = _rows(rows, pid, "AAPL")
    assert shares.outcome != "open" and shares.open_qty == 0
    assert shares.exit_price == D("220.00") and shares.exit_reason == "option_exercise"
    [put] = _rows(rows, pid, PUT)
    assert put.open_qty == 0 and put.exit_price == D(30)
    # minor 1: the journal rows of an option speak in contracts too
    assert (put.contracts, put.open_contracts) == (1, 0)
    assert (shares.contracts, shares.open_contracts) == (None, None)


async def test_exercised_call_buys_the_shares_with_a_fill(maker, redis, qs):
    """I3: the shares an exercise buys open a trade in the fills, so selling them later
    closes it (no phantom short)."""
    from smtrading.ledger.models import AccountKind, JournalType
    from smtrading.ledger.service import LineSpec, get_or_create_account, post_journal
    from smtrading.options import expiry
    from smtrading.performance.journal import trade_rows

    pid = await _portfolio(maker)
    await _place(maker, qs, pid, limit_price=D("2.40"))
    async with maker() as s:  # USD for the shares (as a USD-funded portfolio would have)
        acct = await get_or_create_account(s, portfolio_id=pid, asset="USD",
                                           kind=AccountKind.cash)
        eq = await get_or_create_account(s, portfolio_id=None, asset="USD",
                                         kind=AccountKind.system_equity)
        await post_journal(s, type=JournalType.DEPOSIT, lines=[
            LineSpec(acct.id, D(30000)), LineSpec(eq.id, D(-30000))],
            author_type="system", author_id=None)
        assert await expiry.settle_expired(s, qs, date(2027, 1, 15)) >= 1
        await s.commit()
    async with maker() as s:
        [shares] = _rows(await trade_rows(s, qs), pid, "AAPL")
    assert (shares.direction, shares.outcome, shares.open_qty) == ("long", "open", D(100))
    assert shares.entry_price == D("220.00")
    _fresh_aapl(qs)
    await _place(maker, qs, pid, symbol="AAPL", side=OrderSide.sell, type=OrderType.market,
                 limit_price=None)
    async with maker() as s:
        [shares] = _rows(await trade_rows(s, qs), pid, "AAPL")
    assert shares.direction == "long" and shares.open_qty == 0 and shares.outcome != "open"
