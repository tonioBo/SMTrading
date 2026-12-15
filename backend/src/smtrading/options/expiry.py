"""Expiry of the simulated options (spec opzioni §6). Runs for every local portfolio holding
options, also with the system switch off (a position never stays open past its expiry).

- `close_before_expiry` (every 5 minutes): a long option whose expiry is
  `options_close_days_before` trading days ahead or less gets, from 15:00 New York (or
  one hour before an early close), a `system` sell-to-close limit at the bid, unless an
  order on it is already open; a notification says so.
- `settle_expired` (daily after the close, with catch-up): every position on a contract
  expired on or before `day`. Out of the money (intrinsic < 0.01): `expire`, the position
  to zero at price 0. In the money: `exercise` when the portfolio can (a call: the USD
  cash for the shares; a put: the shares), recorded as the option closed at its intrinsic
  value and the shares bought/sold at the underlying's price (cash at the strike, net),
  the shares' leg also as a filled `system` order with its fill (`opt-exercise-<symbol>`)
  so the fill-based views (trade journal, Resoconto, strategies) see the shares move;
  otherwise `cash_settle` at the intrinsic value with a note. The contract's instrument is
  deactivated. The underlying's price is the current one on the expiry day (the job runs
  after the close); a run caught up on a later day uses the expiry day's close (daily
  bar), or the current price when no bar is available.

Portfolios linked to a broker are left to the broker (its own activities, spec §6).
"""

import logging
import uuid
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, localcontext
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.common.errors import SMTError
from smtrading.common.money import decimal_to_str, quantize_money
from smtrading.engine.models import (
    OPEN_STATUSES,
    Fill,
    Order,
    OrderSide,
    OrderStatus,
    OrderType,
    TimeInForce,
)
from smtrading.engine.quotesource import QuoteSource
from smtrading.events import notify, queue_track, queue_untrack
from smtrading.instruments.market_hours import session_on
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.ledger.models import AccountKind, JournalType
from smtrading.ledger.service import LineSpec, get_or_create_account, post_journal
from smtrading.options.greeks import intrinsic
from smtrading.options.models import OptionContract, OptionEvent
from smtrading.options.occ import OPTION_MULTIPLIER
from smtrading.portfolios.locks import lock_portfolio
from smtrading.portfolios.models import Portfolio, PortfolioStatus
from smtrading.positions.models import Position
from smtrading.positions.service import upsert_position
from smtrading.risk.profiles import effective_risk_profile

log = logging.getLogger(__name__)

NY = ZoneInfo("America/New_York")
CLOSE_FROM = time(15)  # New York
EARLY_CLOSE_LEAD = timedelta(hours=1)
MIN_INTRINSIC = Decimal("0.01")
AUTHOR = "options-expiry"
_PREC = 60


async def _real_money(session: AsyncSession, portfolio: Portfolio) -> bool:
    """The portfolio is on a real-money link (LIVE_KINDS)."""
    if portfolio.broker_link_id is None:
        return False
    from smtrading.brokers.live import LIVE_KINDS
    from smtrading.brokers.models import BrokerLink
    link = await session.get(BrokerLink, portfolio.broker_link_id)
    return link is not None and link.kind in LIVE_KINDS


async def _tell(session: AsyncSession, kind: str, payload: dict, portfolio: Portfolio) -> None:
    """The option event on Telegram (an order-side message: «eng»), in contracts."""
    from smtrading.options.display import option_event_text
    from smtrading.telegram.outbox import enqueue

    text = option_event_text(kind, payload, portfolio.name)
    if text is not None and not await _real_money(session, portfolio):
        from smtrading.telegram.render import SIMULATED_HEAD
        text = SIMULATED_HEAD + text  # owner 14/12: a simulated portfolio's message says so
    if text is not None:
        await enqueue(session, source="system:eng", category="event",
                      level="warning" if kind == "option_exercise" else "info", text=text)


async def _held_options(session: AsyncSession) -> list[tuple[Position, OptionContract, Portfolio]]:
    """Open option positions of local (unlinked, not archived) portfolios."""
    rows = (await session.execute(
        select(Position, OptionContract, Portfolio)
        .join(OptionContract, OptionContract.symbol == Position.symbol)
        .join(Portfolio, Portfolio.id == Position.portfolio_id)
        .where(Position.qty != 0, Portfolio.status != PortfolioStatus.archived,
               Portfolio.broker_link_id.is_(None))
        .order_by(Position.portfolio_id, Position.symbol)
    )).all()
    return [tuple(r) for r in rows]


def _trading_days_until(market: str, today: date, expiry: date) -> int:
    """Trading sessions after `today` up to and including `expiry` (0 on the expiry day)."""
    n, day = 0, today
    while day < expiry and n < 30:
        day += timedelta(days=1)
        if session_on(market, day) is not None:
            n += 1
    return n


def _close_window_open(market: str, now: datetime) -> bool:
    """From 15:00 New York, or one hour before an early close."""
    local = now.astimezone(NY)
    sess = session_on(market, local.date())
    if sess is None:
        return False
    _open, close, _early = sess
    start = min(datetime.combine(local.date(), CLOSE_FROM, NY), close - EARLY_CLOSE_LEAD)
    return start <= now < close


async def close_before_expiry(session: AsyncSession, qs: QuoteSource, now: datetime) -> int:
    """Sell-to-close limits at the bid sent (each in a savepoint); does not commit."""
    from smtrading.engine.service import PlaceOrderRequest, place_order

    sent = 0
    for position, contract, portfolio in await _held_options(session):
        if position.qty <= 0:
            continue
        inst = await session.get(Instrument, position.symbol)
        market = inst.market if inst is not None else "NASDAQ"
        today = now.astimezone(NY).date()
        profile = await effective_risk_profile(session, portfolio)
        lead = profile.options_close_days_before if profile is not None else 1
        if contract.expiry < today or _trading_days_until(market, today, contract.expiry) > lead:
            continue
        if not _close_window_open(market, now):
            continue
        busy = await session.scalar(select(Order.id).where(
            Order.portfolio_id == portfolio.id, Order.symbol == position.symbol,
            Order.status.in_(OPEN_STATUSES)).limit(1))
        if busy is not None:
            continue
        try:
            q = (await qs.get_quotes([position.symbol])).get(position.symbol)
        except SMTError:
            q = None
        if q is None or q.bid is None or q.bid <= 0:
            log.warning("option %s of %s: no bid to close before expiry", position.symbol,
                        portfolio.id)
            continue
        symbol, qty = position.symbol, position.qty
        # one automatic close per trading day: an unfilled one (expired at the close, or
        # canceled by a person) is sent again the next day, never twice the same day
        coid = f"opt-close-{symbol}-{today.isoformat()}"
        if await session.scalar(select(Order.id).where(
                Order.portfolio_id == portfolio.id, Order.client_order_id == coid)) is not None:
            continue
        try:
            async with session.begin_nested():
                order = await place_order(session, qs, PlaceOrderRequest(
                    portfolio_id=portfolio.id, symbol=symbol, side=OrderSide.sell,
                    type=OrderType.limit, tif=TimeInForce.day, qty=qty,
                    limit_price=q.bid, source="system", reduce_only=True,
                    client_order_id=coid), now=now)
                contracts = int(qty / OPTION_MULTIPLIER)
                payload = {"symbol": symbol, "contracts": contracts,
                           "limit_price": decimal_to_str(q.bid),
                           "expiry": contract.expiry.isoformat(), "order_id": str(order.id)}
                await notify(session, portfolio_id=portfolio.id, kind="option_close_before",
                             payload=payload)
                await _tell(session, "option_close_before", payload, portfolio)
                session.add(OptionEvent(
                    portfolio_id=portfolio.id, symbol=symbol, kind="close_before",
                    contracts=contracts, strike=contract.strike, source="sim",
                    order_id=order.id, note="chiusura prima della scadenza"))
        except SMTError as e:
            log.warning("option %s of %s not closed before expiry: %s", symbol,
                        portfolio.id, e.message)
            continue
        await session.flush()
        sent += 1
    return sent


async def _expiry_close(qs: QuoteSource, symbol: str, expiry: date) -> Decimal | None:
    """The underlying's close of the expiry day (its daily bar), for a settlement caught up
    on a later day; None when the source has no bars or none for that day."""
    get_bars = getattr(qs, "get_bars", None)
    if get_bars is None:
        return None
    from smtrading.marketdata.types import Timeframe

    start = datetime.combine(expiry, time(0), NY).astimezone(UTC)
    try:
        bars = await get_bars(symbol, Timeframe.d1, start, start + timedelta(days=1))
    except Exception:  # noqa: BLE001 - a data error must not stop the settlement
        log.warning("%s: no daily bar for %s, settling at the current price", symbol, expiry)
        return None
    return bars[-1].close if bars and bars[-1].close > 0 else None


async def _settlement_price(qs: QuoteSource, contract: OptionContract,
                            now: datetime) -> Decimal | None:
    """The underlying's price the expiry settles at: the current one on the expiry day
    (the job runs after the close), the expiry day's close when caught up later."""
    if ny_today(now) > contract.expiry:
        close = await _expiry_close(qs, contract.underlying, contract.expiry)
        if close is not None:
            return close
    return await _spot(qs, contract.underlying)


async def _spot(qs: QuoteSource, symbol: str) -> Decimal | None:
    try:
        q = (await qs.get_quotes([symbol])).get(symbol)
    except SMTError:
        return None
    if q is None:
        return None
    if q.last is not None:
        return q.last
    if q.bid is not None and q.ask is not None:
        return (q.bid + q.ask) / 2
    return None


async def _move(session: AsyncSession, portfolio_id, asset: str, kind: AccountKind,
                amount: Decimal, lines: list[LineSpec]) -> None:
    """`amount` into the portfolio's account, its opposite into the system equity."""
    acct = await get_or_create_account(session, portfolio_id=portfolio_id, asset=asset, kind=kind)
    eq = await get_or_create_account(session, portfolio_id=None, asset=asset,
                                     kind=AccountKind.system_equity)
    lines += [LineSpec(acct.id, amount), LineSpec(eq.id, amount.copy_negate())]


async def _balance(session: AsyncSession, portfolio_id, asset: str, kind: AccountKind) -> Decimal:
    from smtrading.ledger.models import Account, AccountBalance

    value = await session.scalar(
        select(AccountBalance.balance).join(Account, Account.id == AccountBalance.account_id)
        .where(Account.portfolio_id == portfolio_id, Account.asset == asset, Account.kind == kind))
    return value or Decimal(0)


async def _close_option_position(session: AsyncSession, position: Position,
                                 price: Decimal) -> None:
    """The option's projection row closed at `price` (0 when worthless: apply_fill wants
    a positive price)."""
    row = (await session.execute(
        select(Position).where(Position.portfolio_id == position.portfolio_id,
                               Position.symbol == position.symbol)
        .with_for_update().execution_options(populate_existing=True))).scalar_one()
    with localcontext() as ctx:
        ctx.prec = _PREC
        row.realized_pnl = row.realized_pnl + (price - row.avg_price) * row.qty
    row.qty, row.avg_price, row.opened_at = Decimal(0), Decimal(0), None
    await session.flush()


EXERCISE_PREFIX = "opt-exercise-"


def _exercise_order(portfolio: Portfolio, symbol: str, contract: OptionContract,
                    qty: Decimal, spot: Decimal) -> Order:
    """The `system` order, already filled, of the shares an exercise buys (call) or sells
    (put) at the underlying's price: the ledger books them in the expiry's journal, the
    order and its fill let the fill-based views (trade journal, Resoconto, strategies)
    see them. The trade journal names it «Esercitata»."""
    side = OrderSide.buy if contract.right == "call" else OrderSide.sell
    return Order(
        portfolio_id=portfolio.id, agent_id=None, symbol=contract.underlying, side=side,
        type=OrderType.market, tif=TimeInForce.day, qty=qty, filled_qty=qty,
        avg_fill_price=spot, status=OrderStatus.filled, source="system",
        reduce_only=side == OrderSide.sell, client_order_id=f"{EXERCISE_PREFIX}{symbol}")


async def _settle_one(session: AsyncSession, qs: QuoteSource, position: Position,
                      contract: OptionContract, portfolio: Portfolio, now: datetime) -> str:
    await lock_portfolio(session, portfolio.id)
    qty = position.qty
    contracts = int(abs(qty) / OPTION_MULTIPLIER)
    spot = await _settlement_price(qs, contract, now)
    value = intrinsic(contract.right, contract.strike, spot) if spot is not None else Decimal(0)
    if spot is None:
        log.error("option %s of %s: underlying price unknown at expiry, settled as worthless",
                  position.symbol, portfolio.id)
    lines: list[LineSpec] = []
    note = None
    await _move(session, portfolio.id, position.symbol, AccountKind.position, -qty, lines)
    if value < MIN_INTRINSIC:
        kind, price = "expire", Decimal(0)
    else:
        price = value
        with localcontext() as ctx:
            ctx.prec = _PREC
            credit = quantize_money(value * qty, "USD")
            shares = qty  # 100 shares per contract (standard contracts)
            stock_value = quantize_money(spot * shares, "USD")
        usd = await _balance(session, portfolio.id, "USD", AccountKind.cash)
        held = await _balance(session, portfolio.id, contract.underlying, AccountKind.position)
        await _move(session, portfolio.id, "USD", AccountKind.cash, credit, lines)
        can_call = contract.right == "call" and usd + credit >= stock_value
        can_put = contract.right == "put" and held >= shares
        if contract.standard and qty > 0 and (can_call or can_put):
            kind = "exercise"
            sign = Decimal(1) if contract.right == "call" else Decimal(-1)
            await _move(session, portfolio.id, contract.underlying, AccountKind.position,
                        sign * shares, lines)
            await _move(session, portfolio.id, "USD", AccountKind.cash,
                        (sign * stock_value).copy_negate(), lines)
        else:
            kind = "cash_settle"
            note = ("liquidata al valore intrinseco: "
                    + ("contanti in USD insufficienti per le azioni" if contract.right == "call"
                       else "azioni non possedute"))
    reason = {"expire": "scadenza", "exercise": "esercizio a scadenza",
              "cash_settle": "liquidazione a scadenza"}[kind]
    stock_order = None
    if kind == "exercise":  # the shares' leg is a fill too (the fill-based views see it)
        stock_order = _exercise_order(portfolio, position.symbol, contract, qty, spot)
        session.add(stock_order)
        await session.flush()
    fill_id = uuid.uuid4() if stock_order is not None else None
    journal = await post_journal(
        session, type=JournalType.CORPORATE_ACTION, lines=lines, author_type="system",
        author_id=AUTHOR, reason=f"{reason} {position.symbol}",
        order_id=stock_order.id if stock_order is not None else None, fill_id=fill_id,
        allow_negative=frozenset({AccountKind.position}) if qty < 0 else frozenset())
    await _close_option_position(session, position, price)
    if stock_order is not None:
        stock = await upsert_position(session, portfolio.id, contract.underlying,
                                      stock_order.side, qty, spot)
        if stock.qty == 0:
            queue_untrack(session, contract.underlying, "positions")
        elif stock.qty == qty and stock_order.side == OrderSide.buy:
            queue_track(session, contract.underlying, "positions")
        session.add(Fill(
            id=fill_id, order_id=stock_order.id, portfolio_id=portfolio.id,
            symbol=contract.underlying, side=stock_order.side, qty=qty, price=spot,
            quote_last=spot, source="sim", fee_amount=Decimal(0), fee_currency="USD",
            fee_rule_id=None, journal_id=journal.id))
        await session.flush()
    session.add(OptionEvent(
        portfolio_id=portfolio.id, symbol=position.symbol, kind=kind, contracts=contracts,
        strike=contract.strike, underlying_price=spot, source="sim", note=note))
    payload = {"symbol": position.symbol, "contracts": contracts,
               "intrinsic": decimal_to_str(value), "underlying_price":
               None if spot is None else decimal_to_str(spot), "note": note}
    await notify(session, portfolio_id=portfolio.id, kind=f"option_{kind}", payload=payload)
    await _tell(session, f"option_{kind}", payload, portfolio)
    return kind


async def settle_expired(session: AsyncSession, qs: QuoteSource, day: date,
                         now: datetime | None = None) -> int:
    """Settles every position on a contract expired on or before `day` (so a missed day is
    settled by the next run as well, at the expiry day's close); deactivates the expired
    contracts. Each position in a savepoint; does not commit."""
    now = now or datetime.now(UTC)
    n = 0
    for position, contract, portfolio in await _held_options(session):
        if contract.expiry > day:
            continue
        symbol, pid = position.symbol, portfolio.id
        try:
            async with session.begin_nested():
                kind = await _settle_one(session, qs, position, contract, portfolio, now)
        except Exception:
            log.exception("option %s of %s not settled", symbol, pid)
            continue
        log.info("option %s of %s: %s", symbol, pid, kind)
        n += 1
    expired = list(await session.scalars(
        select(Instrument).join(OptionContract, OptionContract.symbol == Instrument.symbol)
        .where(OptionContract.expiry <= day, Instrument.active.is_(True),
               Instrument.asset_class == AssetClass.us_option)))
    for inst in expired:
        inst.active = False
    await session.flush()
    return n


def ny_today(now: datetime | None = None) -> date:
    return (now or datetime.now(UTC)).astimezone(NY).date()


EXPIRY_JOB = "option expiry"


async def run_option_expiry(session: AsyncSession, qs: QuoteSource, day: date) -> int:
    """The scheduler's daily job: `settle_expired(day)`, the day marked done in job_runs,
    committed."""
    from sqlalchemy.dialects.postgresql import insert

    from smtrading.risk.models import JobRun

    n = await settle_expired(session, qs, day)
    await session.execute(insert(JobRun).values(job=EXPIRY_JOB, key=day.isoformat())
                          .on_conflict_do_nothing())
    await session.commit()
    return n
