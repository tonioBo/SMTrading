"""execute_fill: the single place where an order moves money.

Lock order: portfolio row (FOR UPDATE) -> order row (FOR UPDATE) -> chain lock (inside
post_journal). Nothing here commits; on SMTError the caller rolls the transaction back.

Redis side effects (the `order.filled` event, position tracking) are only queued on the
session; callers must `await session.commit()` and then
`await events.dispatch_post_commit(session, redis)` (or `discard_post_commit` on rollback).

A fill is split into the part that reduces the current position (close) and the part
that opens/adds (open), posted together in one TRADE journal:
- long proceeds go to cash[ccy] (repaying a margin loan in ccy); short proceeds go to
  collateral[ccy] and the position account goes negative;
- a cover pays from collateral[ccy] first, then cash[ccy], then FX from base / a loan;
  when no short in ccy is left, the remaining collateral is released to cash.
  Collateral is pooled per currency: what one short draws is not tied to its own
  proceeds, so a cover at a loss may use collateral posted by another short in ccy;
- a fill that opens exposure must leave buying_power_raw >= 0 (Ruling R8), measured on
  a valuation without cached (stale) quotes, else PROVIDER_UNAVAILABLE (retryable);
- status at fill (I3, not for LIQUIDATION journals): a locked portfolio fills nothing
  (PORTFOLIO_LOCKED); a reduce_only portfolio only fills purely reducing fills
  (REDUCE_ONLY); with the kill switch on, a fill that opens exposure is refused
  (KILL_SWITCH_ACTIVE), and so it is while a trading halt covers the portfolio
  (TRADING_HALTED, risk.halts); a fill that would increase a position of an ended
  «piano» still being closed, or turn it to the other side, is refused (RISK_LIMIT_EXCEEDED,
  details reason `plan_grace`, goals.plans): a resting entry placed before the end never
  adds to it;
- a reduce_only order (Ruling R22: closes, bracket exits) is clamped to |position|; with
  nothing to reduce (flat, or held on the order's side) it is canceled with reason
  `nothing_to_reduce` and no journal;
- a fill that leaves the position flat cancels the symbol's other open bracket exits
  (`_cancel_orphan_exits`, reason `position_closed`): after a plain sell they would
  otherwise stay open and act on the next position opened in that symbol;
- no network I/O under the chain lock (I2): every quote/fx rate is read through a
  MemoQuoteSource, prefetched before the first post_journal and frozen from then on;
- broker fills (`source="broker"`, Rulings R2 and R7): quantity and price come from the
  broker (no slippage, no quote in the price); a `quote` passed with them is only recorded on
  the Fill (bid/ask seen at sync, 05/12); fee, FX and funding work as usual. They record what
  already happened at the broker, so the status/kill switch/short/buying power checks
  are skipped and a shortfall becomes a margin loan instead of a refusal. A reduce_only
  clamp still applies to the journal; the order's progress follows the broker;
- partial fills (fill_qty given): the order is `partially_filled` until its filled
  quantity reaches qty (or `final`); avg_fill_price is the weighted average; OCO
  siblings and bracket children are only activated once it is `filled`;
- a purely reducing fill is never blocked:
  - R9: when cash[fee_ccy] cannot pay the whole fee, the whole fee is converted into ccy
    (ROUND_UP) and charged there, out of proceeds/collateral;
  - R12: it may borrow even at leverage 1, but first converts from base and then from
    ANY other cash currency (usual FX journal and fx fee).
"""

import logging
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_DOWN, ROUND_UP, Decimal, localcontext
from typing import Literal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from smtrading.activity.mapping import ActivityDraft
from smtrading.activity.models import ActivityLevel
from smtrading.activity.service import record_activity
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.common.money import decimal_to_str, quantize_money
from smtrading.engine.models import (
    FILLABLE_STATUSES,
    OPEN_STATUSES,
    BrokerState,
    Fill,
    Order,
    OrderSide,
    OrderStatus,
    OrderType,
)
from smtrading.engine.prefetch import prefetch_portfolio
from smtrading.engine.pricing import fair_view, notional_to_qty
from smtrading.engine.pricing import fill_price as fill_price_of
from smtrading.engine.quotesource import MemoQuoteSource, QuoteSource
from smtrading.events import queue_event, queue_track, queue_untrack
from smtrading.fees.calculator import FeeRuleData, compute_fx_fee, compute_trade_fee, lots_of
from smtrading.fees.resolver import load_rules, resolve_rule
from smtrading.goals.plans import adds_to, open_closure, plan_closing_error
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.instruments.service import floor_to_lot, position_lot_of
from smtrading.ledger.models import Account, AccountBalance, AccountKind, Journal, JournalType
from smtrading.ledger.service import LineSpec, get_balance, get_or_create_account, post_journal
from smtrading.marketdata.types import Quote
from smtrading.portfolios.locks import lock_portfolio
from smtrading.portfolios.models import ARCHIVED_MESSAGE, Portfolio, PortfolioStatus
from smtrading.portfolios.service import get_cash_balances
from smtrading.positions.models import Position
from smtrading.positions.service import upsert_position
from smtrading.risk.halts import covering_halt, halt_message
from smtrading.risk.profiles import effective_risk_profile
from smtrading.risk.settings import get_default_spread_bps, is_kill_switch_on
from smtrading.valuation.service import value_portfolio

log = logging.getLogger(__name__)

_PREC = 60
NOTHING_TO_REDUCE = "nothing_to_reduce"


@dataclass
class FillResult:
    order: Order
    fill: Fill
    journals: list[Journal]


def broker_live(order: Order) -> bool:
    """The order exists (or may exist) at the broker: canceling it needs the broker."""
    return order.broker_link_id is not None and (
        order.broker_status not in (None, BrokerState.TO_SEND)
        or order.broker_sent_at is not None
    )


async def _held(session: AsyncSession, portfolio_id: UUID, symbol: str) -> Decimal:
    return await session.scalar(
        select(AccountBalance.balance)
        .join(Account, AccountBalance.account_id == Account.id)
        .where(Account.portfolio_id == portfolio_id, Account.asset == symbol,
               Account.kind == AccountKind.position)
    ) or Decimal(0)


async def _lots(session: AsyncSession, symbol: str, qty: Decimal) -> Decimal:
    """An exit quantity taken from what is held, floored to the instrument's lot (Alpaca
    crypto keeps its buy fee in the coin: the position is finer than the lot). Below one
    lot it is left as it is (the fee residue, closed by BrokerSync: `write_off_dust`)."""
    floored = floor_to_lot(qty, await position_lot_of(session, symbol))
    return floored if floored > 0 else qty


async def _check_plan(session: AsyncSession, portfolio_id: UUID, symbol: str) -> None:
    """A position of an ended piano still being closed takes no addition (goals.plans)."""
    closing = await open_closure(session, portfolio_id, symbol)
    if closing is not None:
        raise plan_closing_error(symbol)


async def plan_refusal(session: AsyncSession, order: Order) -> SMTError | None:
    """The plan_grace refusal of an open order whose rest would add to (or turn) a
    position of an ended piano still being closed; None for any other order (reduce_only
    ones included: they never add)."""
    if order.reduce_only:
        return None
    held = await _held(session, order.portfolio_id, order.symbol)
    remaining = None if order.qty is None else order.qty - (order.filled_qty or Decimal(0))
    if remaining is not None and remaining <= 0:
        return None
    if not adds_to(held, order.side == OrderSide.buy, remaining):
        return None
    closing = await open_closure(session, order.portfolio_id, order.symbol)
    return None if closing is None else plan_closing_error(order.symbol)


async def broker_send_check(
    session: AsyncSession, portfolio: Portfolio, order: Order, *, clamp: bool = True,
    status_checks: bool = True,
) -> bool:
    """The fill-time local checks for an order about to be sent to the broker (the same
    the simulator applies at fill, I3): raises PORTFOLIO_LOCKED / REDUCE_ONLY /
    KILL_SWITCH_ACTIVE / TRADING_HALTED, and RISK_LIMIT_EXCEEDED (plan_grace) for an order
    that would add to a position of an ended piano; for a reduce_only order clamps qty to
    the position and returns False when there is nothing to reduce (`clamp=False`: an
    order already at the broker, qty left as is). The caller holds the portfolio lock."""
    held = await _held(session, portfolio.id, order.symbol)
    buy = order.side == OrderSide.buy
    closing = held != 0 and (held > 0) != buy
    remaining = None if order.qty is None else order.qty - (order.filled_qty or Decimal(0))
    if order.reduce_only:
        if not closing:
            return False
        if clamp and remaining is not None and remaining > abs(held):
            size = await _lots(session, order.symbol, abs(held))
            order.qty = (order.filled_qty or Decimal(0)) + size
            remaining = size
    reducing = closing and (
        order.reduce_only if remaining is None else remaining <= abs(held)
    )
    if status_checks:  # skipped for a margin liquidation (always goes)
        await _check_status(session, portfolio, reducing, order.symbol)
        if not reducing:
            await _check_plan(session, portfolio.id, order.symbol)
    return True


async def oco_in_flight(session: AsyncSession, order: Order) -> bool:
    """Plan 29 (A): an open OCO sibling of this synthetic order is being executed at the
    broker (triggered, handed to BrokerSync): the order is suspended, it neither triggers
    nor cancels it. It still protects the position; it is canceled once that sibling is
    filled, and active again if the sibling ends unfilled (refused, failed, expired)."""
    if not order.synthetic or order.oco_group_id is None:
        return False
    return await session.scalar(
        select(Order.id).where(
            Order.oco_group_id == order.oco_group_id, Order.id != order.id,
            Order.status.in_(OPEN_STATUSES), Order.broker_link_id.is_not(None),
            (Order.parent_id.is_(None)) | (Order.parent_id != order.id),
        ).limit(1)
    ) is not None


WAIT = "wait"


async def market_only_sell(session: AsyncSession, order: Order) -> str | None:
    """Plan 29 (B): a sell on a link that takes only market orders (eToro closes FIFO
    positions of the whole account, possibly another portfolio's on a shared link) is
    reduce-only: clamped to what the portfolio holds, less its other sells already at the
    broker. Returns None (go, qty clamped), NOTHING_TO_REDUCE (flat or short: to cancel)
    or WAIT (all of it is being sold by another order: try again later)."""
    if order.side != OrderSide.sell:
        return None
    held = await _held(session, order.portfolio_id, order.symbol)
    if held <= 0:
        return NOTHING_TO_REDUCE
    room = held
    for other in await session.scalars(
        select(Order).where(
            Order.portfolio_id == order.portfolio_id, Order.symbol == order.symbol,
            Order.side == OrderSide.sell, Order.id != order.id,
            Order.status.in_(FILLABLE_STATUSES), Order.broker_link_id.is_not(None),
        )
    ):
        if broker_live(other):
            room -= held if other.qty is None else max(
                other.qty - (other.filled_qty or Decimal(0)), Decimal(0))
    if room <= 0:
        return WAIT
    filled = order.filled_qty or Decimal(0)
    if order.qty is not None and order.qty - filled > room:
        order.qty = filled + await _lots(session, order.symbol, room)
    return None


async def hand_to_broker(session: AsyncSession, order: Order, link_id: UUID) -> bool:
    """Ruling R10 (a) / R11: a simulated trigger on a broker-linked portfolio (trailing
    stop) becomes a market order sent by BrokerSync, keeping its own reduce_only flag;
    nothing fills locally. The fill-time checks run first (broker_send_check): an error
    is raised for the caller to reject the order; False when a reduce_only order had
    nothing to reduce (canceled here) or, for a synthetic order (plan 29), when it waits
    (an OCO sibling in flight, or its position already being sold: left as it is)."""
    portfolio = await session.get(Portfolio, order.portfolio_id)
    if order.synthetic:
        if await oco_in_flight(session, order):
            return False
        verdict = await market_only_sell(session, order)
        if verdict == WAIT:
            return False
        if verdict == NOTHING_TO_REDUCE:
            _cancel_nothing_to_reduce(session, order)
            await session.flush()
            return False
    if not await broker_send_check(session, portfolio, order):
        _cancel_nothing_to_reduce(session, order)
        await session.flush()
        return False
    if order.synthetic:
        # plan 29: it keeps its own type and prices (BrokerSync sends it at market); a
        # fired stop reads `triggered` like any stop; its OCO siblings are suspended
        # (oco_in_flight) until it fills, so two legs never both go to the broker
        if order.type in (OrderType.stop, OrderType.stop_limit, OrderType.trailing_stop):
            order.status = OrderStatus.triggered
        else:
            order.status = OrderStatus.pending
    else:
        order.type = OrderType.market
        order.trail_pct = order.trail_amount = None  # trail_ref_price records the trigger
        order.status = OrderStatus.pending
    order.broker_link_id = link_id
    order.broker_status = BrokerState.TO_SEND
    order.updated_at = datetime.now(UTC)
    if order.synthetic:
        await _stop_entry_rest(session, order)
    return True


def _no_buying_power(message: str, **details) -> SMTError:
    return SMTError(
        ErrorCode.INSUFFICIENT_BUYING_POWER, message,
        {k: decimal_to_str(v) if isinstance(v, Decimal) else v for k, v in details.items()},
    )


def _money_step(ccy: str) -> Decimal:
    return Decimal(1).scaleb(quantize_money(Decimal(0), ccy).as_tuple().exponent)


class _Accounts:
    """Per-call cache of accounts and their balances."""

    def __init__(self, session: AsyncSession, portfolio_id: UUID) -> None:
        self._s = session
        self._pid = portfolio_id
        self._ids: dict[tuple[bool, str, AccountKind], UUID] = {}

    async def id(self, asset: str, kind: AccountKind, *, system: bool = False) -> UUID:
        key = (system, asset, kind)
        if key not in self._ids:
            acct = await get_or_create_account(
                self._s, portfolio_id=None if system else self._pid, asset=asset, kind=kind
            )
            self._ids[key] = acct.id
        return self._ids[key]

    async def balance(self, asset: str, kind: AccountKind) -> Decimal:
        return await get_balance(self._s, await self.id(asset, kind))


@dataclass
class _FxLeg:
    src: str  # currency sold
    ccy: str  # currency bought
    bought: Decimal  # b, in ccy
    paid: Decimal  # a, in src
    fee: Decimal  # in src


@dataclass(frozen=True)
class AccountSettlement:
    """A broker fill settled in the broker account's currency (an eToro USD account): the
    instrument currency is bought with (a buy) or sold for (a sell) `ccy` at `rate` (units
    of `ccy` per unit of the instrument currency), the broker's own conversion of that fill
    when known, else the current rate (`broker_rate` False: the journal says so). No FX
    fee: the broker's rate already holds its margin."""

    ccy: str
    rate: Decimal
    broker_rate: bool
    # a buy: the account-currency amount the broker debited for this fill, when known
    # (eToro's dollars to the cent); else qty × price × rate
    paid: Decimal | None = None
    # the broker's rate was compared with the current one (False: no current rate)
    checked: bool = True

    def reason(self) -> str:
        text = f"{self.rate.normalize():f}"
        if not self.broker_rate:
            return (f"cambio al tasso corrente sul conto in {self.ccy} ({text}): il broker "
                    "non ha dato il suo")
        return f"cambio del broker sul conto in {self.ccy}: {text}" + (
            "" if self.checked else " (non controllato: cambio corrente non disponibile)")


def _fx_cost(rule: FeeRuleData, b: Decimal, rate: Decimal, src: str) -> tuple[Decimal, Decimal]:
    with localcontext() as ctx:
        ctx.prec = _PREC
        a = quantize_money(b / rate, src, rounding=ROUND_UP)
    return a, compute_fx_fee(rule, a, src)


def _max_affordable(
    rule: FeeRuleData, available: Decimal, rate: Decimal, src: str, ccy: str
) -> Decimal:
    """Largest b (in ccy) whose cost a + fx fee fits in `available` src cash."""
    if available <= 0:
        return Decimal(0)
    with localcontext() as ctx:
        ctx.prec = _PREC
        b = quantize_money(
            available / (1 + rule.fx_pct / 100) * rate, ccy, rounding=ROUND_DOWN
        )
        step = _money_step(ccy)
        while b > 0 and sum(_fx_cost(rule, b, rate, src)) > available:
            b -= step
    return max(b, Decimal(0))


async def _plan_funding(
    qs: QuoteSource,
    accts: _Accounts,
    *,
    rule: FeeRuleData,
    base: str,
    may_borrow: bool,
    other_sources: list[str],
    needs: dict[str, Decimal],
    incoming: dict[str, Decimal],
) -> tuple[list[_FxLeg], dict[str, Decimal]]:
    """Cover `needs` from cash, then FX from base, then FX from `other_sources` (in order),
    then a margin loan when `may_borrow`. Shortfalls in non-base currencies come first."""
    legs: list[_FxLeg] = []
    borrow: dict[str, Decimal] = {}
    with localcontext() as ctx:
        ctx.prec = _PREC
        avail: dict[str, Decimal] = {}
        for c in sorted({base, *needs, *incoming, *other_sources}):
            avail[c] = (
                await accts.balance(c, AccountKind.cash)
                + incoming.get(c, Decimal(0)) - needs.get(c, Decimal(0))
            )
        targets = sorted(c for c in needs if c != base and avail[c] < 0)
        if avail[base] < 0:
            targets.append(base)
        for ccy in targets:
            short = avail[ccy].copy_negate()
            sources = [c for c in [base, *other_sources] if c != ccy]
            for src in sources:
                if short <= 0 or avail[src] <= 0:
                    continue
                rate = await qs.get_fx_rate(src, ccy)
                b = short
                a, fee = _fx_cost(rule, b, rate, src)
                if a + fee > avail[src]:
                    if not may_borrow:
                        break  # fail below with the full shortfall
                    b = _max_affordable(rule, avail[src], rate, src, ccy)
                    if b <= 0:
                        continue
                    a, fee = _fx_cost(rule, b, rate, src)
                legs.append(_FxLeg(src=src, ccy=ccy, bought=b, paid=a, fee=fee))
                avail[src] -= a + fee
                short -= b
            if short > 0:
                if not may_borrow:
                    raise _no_buying_power("insufficient cash", currency=ccy, shortfall=short)
                borrow[ccy] = short
            avail[ccy] = Decimal(0)
    return legs, borrow


async def _fx_lines(accts: _Accounts, legs: list[_FxLeg]) -> list[LineSpec]:
    lines: list[LineSpec] = []
    for leg in legs:
        lines += [
            LineSpec(await accts.id(leg.src, AccountKind.cash), leg.paid.copy_negate()),
            LineSpec(await accts.id(leg.src, AccountKind.system_fx, system=True), leg.paid),
            LineSpec(
                await accts.id(leg.ccy, AccountKind.system_fx, system=True),
                leg.bought.copy_negate(),
            ),
            LineSpec(await accts.id(leg.ccy, AccountKind.cash), leg.bought),
        ]
        if leg.fee > 0:
            lines += [
                LineSpec(await accts.id(leg.src, AccountKind.cash), leg.fee.copy_negate()),
                LineSpec(
                    await accts.id(leg.src, AccountKind.system_fees, system=True), leg.fee
                ),
            ]
    return lines


async def _check_short_allowed(
    session: AsyncSession, portfolio: Portfolio, instrument: Instrument
) -> None:
    profile = await effective_risk_profile(session, portfolio)
    if profile is not None and not profile.short_allowed:
        raise SMTError(
            ErrorCode.SHORT_NOT_ALLOWED, "short selling is disabled by the profile",
            {"symbol": instrument.symbol},
        )
    if not instrument.shortable:
        raise SMTError(
            ErrorCode.SHORT_NOT_ALLOWED, f"{instrument.symbol} is not shortable",
            {"symbol": instrument.symbol},
        )


@dataclass(frozen=True)
class _Split:
    after: Decimal  # position after the fill
    close_qty: Decimal  # part that reduces the current position
    open_qty: Decimal  # part that opens or adds
    close_notional: Decimal
    open_notional: Decimal

    @property
    def reducing(self) -> bool:
        return self.open_qty == 0


def _split_fill(
    held: Decimal, buy: bool, qty: Decimal, price: Decimal, notional: Decimal, ccy: str
) -> _Split:
    with localcontext() as ctx:
        ctx.prec = _PREC
        after = held + qty if buy else held - qty
        close_qty = min(qty, abs(held)) if held != 0 and (held > 0) != buy else Decimal(0)
        open_qty = qty - close_qty
        close_notional = notional if open_qty == 0 else quantize_money(close_qty * price, ccy)
        return _Split(after, close_qty, open_qty, close_notional, notional - close_notional)


async def _plan_release(
    session: AsyncSession, accts: _Accounts, portfolio_id: UUID, *, symbol: str, ccy: str,
    split: _Split, ccy_charge: Decimal,
) -> Decimal:
    """Collateral[ccy] released to cash for a cover: what the cover (and its fee in ccy)
    costs, or all of it once no short in `ccy` is left."""
    collateral = await accts.balance(ccy, AccountKind.collateral)
    if split.after >= 0 and not await _has_other_short(session, portfolio_id, ccy, symbol):
        return collateral
    with localcontext() as ctx:
        ctx.prec = _PREC
        return min(collateral, split.close_notional + ccy_charge)


async def _has_other_short(
    session: AsyncSession, portfolio_id: UUID, ccy: str, symbol: str
) -> bool:
    """True if the portfolio is short another instrument quoted in `ccy`."""
    found = await session.scalar(
        select(Account.id)
        .join(AccountBalance, AccountBalance.account_id == Account.id)
        .join(Instrument, Instrument.symbol == Account.asset)
        .where(
            Account.portfolio_id == portfolio_id, Account.kind == AccountKind.position,
            Account.asset != symbol, Instrument.currency == ccy, AccountBalance.balance < 0,
        )
        .limit(1)
    )
    return found is not None


async def _open_siblings(session: AsyncSession, order: Order) -> list[Order]:
    """The order's open OCO siblings (not its own bracket children), locked."""
    if order.oco_group_id is None:
        return []
    return list(await session.scalars(
        select(Order)
        .where(
            Order.oco_group_id == order.oco_group_id,
            Order.id != order.id,
            Order.status.in_(OPEN_STATUSES),
            (Order.parent_id.is_(None)) | (Order.parent_id != order.id),
        )
        .order_by(Order.created_at, Order.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ))


def _cancel_sibling(session: AsyncSession, sibling: Order, now: datetime, *,
                    reason: str = "oco_sibling_filled") -> None:
    sibling.updated_at = now
    if broker_live(sibling):  # canceled once the broker confirms (BrokerSync)
        sibling.broker_status = BrokerState.CANCEL_REQUESTED
        return
    sibling.status = OrderStatus.canceled
    queue_event(session, "order.canceled", {
        "order_id": sibling.id, "portfolio_id": sibling.portfolio_id,
        "agent_id": sibling.agent_id, "symbol": sibling.symbol, "by": "system",
        "reason": reason,
    })


async def _cancel_oco_siblings(session: AsyncSession, order: Order, now: datetime) -> None:
    """Cancel the order's open OCO siblings (at the broker: cancel requested)."""
    for sibling in await _open_siblings(session, order):
        _cancel_sibling(session, sibling, now)


_EXIT_ROLES = ("take_profit", "stop_loss")


async def _cancel_orphan_exits(session: AsyncSession, order: Order, now: datetime) -> None:
    """The position in `order`'s symbol is flat after its fill: cancel that symbol's open
    bracket exits other than `order` (at the broker: cancel requested). A `held` exit
    whose entry is not filled belongs to a bracket still waiting for its entry and is
    kept; so is one already being canceled."""
    entry = aliased(Order)
    exits = await session.scalars(
        select(Order)
        .outerjoin(entry, entry.id == Order.parent_id)
        .where(
            Order.portfolio_id == order.portfolio_id, Order.symbol == order.symbol,
            Order.id != order.id, Order.role.in_(_EXIT_ROLES),
            Order.status.in_(OPEN_STATUSES),
            (Order.status != OrderStatus.held) | (entry.status == OrderStatus.filled),
        )
        .order_by(Order.created_at, Order.id)
        .with_for_update(of=Order)
        .execution_options(populate_existing=True)
    )
    for exit_ in exits:
        if exit_.broker_status == BrokerState.CANCEL_REQUESTED:
            continue
        _cancel_sibling(session, exit_, now, reason="position_closed")


async def _follow_partial(session: AsyncSession, order: Order, held: Decimal, *,
                          final: bool, now: datetime) -> None:
    """Plan 29 (A): a synthetic leg filled in part (`held`: the position now). A sibling
    that closes the position stays, sized to what is left of it; any other sibling is
    canceled once the leg is final (it did execute), kept suspended before. A position
    left below one lot (the coin fee's remainder) is flat."""
    size = floor_to_lot(abs(held), await position_lot_of(session, order.symbol))
    for sibling in await _open_siblings(session, order):
        closing = size > 0 and (held > 0) != (sibling.side == OrderSide.buy)
        if closing and not broker_live(sibling):
            done = sibling.filled_qty or Decimal(0)
            if sibling.qty is not None and sibling.qty - done > size:
                sibling.qty = done + size
                sibling.updated_at = now
        elif final:
            _cancel_sibling(session, sibling, now)


def _exits_query(order: Order):
    return (
        select(Order)
        .where(Order.parent_id == order.id, Order.synthetic.is_(True),
               Order.broker_link_id.is_(None), Order.filled_qty == 0)
        .order_by(Order.created_at, Order.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


async def _released_exits(session: AsyncSession, order: Order) -> list[Order]:
    """The synthetic bracket exits of `order` already active (released by a partial fill)."""
    return list(await session.scalars(
        _exits_query(order).where(Order.status == OrderStatus.pending)))


async def _cover_filled_part(session: AsyncSession, order: Order,
                             exits: list[Order] | None) -> None:
    """K3 (review 15/12 area 6 point 8; from fix/stop-quote-1512): a bracket entry filled in
    part at the broker and still working (a limit, all day) left what it bought without a
    stop until it was over. Its synthetic exits (kept and watched here) are active at once
    for what it filled, as one OCO group, and follow it as it fills. `exits`: those to
    resize (None: every held or active one that is still watched here and untouched).
    Exits sent to the broker with the entry still wait for its end (resizing them there is
    a replace)."""
    if exits is None:
        exits = list(await session.scalars(_exits_query(order).where(
            Order.status.in_((OrderStatus.held, OrderStatus.pending)))))
    if not exits:
        return
    credited = await credited_qty(session, order)  # net of a fee kept in the asset
    size = floor_to_lot(min(order.filled_qty, credited) if credited > 0 else order.filled_qty,
                        await position_lot_of(session, order.symbol))
    if size <= 0:
        return
    now = datetime.now(UTC)
    group = next((e.oco_group_id for e in exits if e.oco_group_id is not None), uuid.uuid4())
    log.info("entry %s filled %s of %s: its exits cover %s", order.id, order.filled_qty,
             order.qty, size)
    for exit_ in exits:
        exit_.status = OrderStatus.pending
        exit_.oco_group_id = group
        exit_.qty = size
        exit_.updated_at = now
    queue_track(session, order.symbol, "orders")


async def _stop_entry_rest(session: AsyncSession, exit_: Order) -> None:
    """A synthetic exit fires while its bracket entry is still working (filled in part):
    the entry's rest is canceled (at the broker: cancel requested), else its limit, now
    on the other side of the market, would open again what the exit closes, unprotected."""
    if exit_.parent_id is None:
        return
    entry = (await session.execute(
        select(Order).where(Order.id == exit_.parent_id).with_for_update()
        .execution_options(populate_existing=True)
    )).scalar_one_or_none()
    if entry is None or entry.status not in OPEN_STATUSES:
        return
    if entry.broker_status == BrokerState.CANCEL_REQUESTED:
        return
    from smtrading.engine.service import cancel_orders  # service imports this module

    log.info("order %s fired: the rest of its entry %s is canceled", exit_.id, entry.id)
    await cancel_orders(session, [entry], by="system")


_REST_TYPES = (OrderType.stop, OrderType.stop_limit, OrderType.trailing_stop, OrderType.limit)


async def protect_rest(session: AsyncSession, order: Order, *,
                       by_request: bool = False) -> Order | None:
    """K3 (Matteo 15/12, review 15/12 area 6 point 8): a synthetic exit (a stop or a
    target, kept here and sent at market by BrokerSync) of a broker-linked portfolio that
    ended `canceled`, `rejected` or `expired` (revisione 16/12 R3) with only part of it
    filled (eToro: one of two position closes failed) leaves the rest of the position
    protected: a new synthetic order like
    it (same type, trigger, limit and trail, same OCO group, role and parent) for the
    quantity left, floored to the lot and at most the position, `pending` (watched by the
    processor again). Nothing for an order canceled on request (`by_request`: the owner or
    an agent canceled it), filled in full, an opening, a position already flat, or an
    order nobody kept here (not synthetic). The new order is returned."""
    if (not order.synthetic or by_request or order.live_flatten or order.qty is None
            or not order.filled_qty or order.filled_qty >= order.qty
            or order.status not in (OrderStatus.canceled, OrderStatus.rejected,
                                    OrderStatus.expired)
            or order.type not in _REST_TYPES):
        return None
    portfolio = await session.get(Portfolio, order.portfolio_id)
    if portfolio is None or portfolio.broker_link_id is None:
        return None
    held = await _held(session, order.portfolio_id, order.symbol)
    if held == 0 or (held > 0) == (order.side == OrderSide.buy):
        return None
    size = floor_to_lot(min(order.qty - order.filled_qty, abs(held)),
                        await position_lot_of(session, order.symbol))
    if size <= 0:
        return None
    now = datetime.now(UTC)
    rest = Order(
        portfolio_id=order.portfolio_id, agent_id=order.agent_id, symbol=order.symbol,
        side=order.side, type=order.type, tif=order.tif, qty=size,
        limit_price=order.limit_price, stop_price=order.stop_price,
        trail_pct=order.trail_pct, trail_amount=order.trail_amount,
        trail_ref_price=order.trail_ref_price, filled_qty=Decimal(0),
        status=OrderStatus.pending, parent_id=order.parent_id,
        oco_group_id=order.oco_group_id, role=order.role, expires_at=order.expires_at,
        valid_until=order.valid_until, source=order.source, reduce_only=order.reduce_only,
        decision_id=order.decision_id, synthetic=True, updated_at=now,
    )
    session.add(rest)
    await session.flush()
    queue_track(session, order.symbol, "orders")
    stop = order.type != OrderType.limit
    price = order.stop_price if stop else order.limit_price
    what = "Stop" if stop else "Obiettivo"
    record_activity(session, ActivityDraft(
        "broker.rest_protected", ActivityLevel.warning, True,
        f"{what} {order.symbol} eseguito in parte ({decimal_to_str(order.filled_qty)} su "
        f"{decimal_to_str(order.qty)}): il resto ({decimal_to_str(size)}) resta protetto da "
        f"un nuovo {'stop' if stop else 'obiettivo'}"
        f"{f' a {decimal_to_str(price)}' if price is not None else ''}",
        {"order_id": rest.id, "from_order_id": order.id, "symbol": order.symbol,
         "qty": size, "filled_qty": order.filled_qty, "type": order.type,
         "stop_price": order.stop_price, "limit_price": order.limit_price},
    ), portfolio_id=order.portfolio_id, agent_id=order.agent_id)
    log.warning("order %s ended with %s of %s filled: the rest %s is protected by order %s",
                order.id, order.filled_qty, order.qty, size, rest.id)
    return rest


async def credited_qty(session: AsyncSession, order: Order) -> Decimal:
    """What the order's fills moved the position by (its fills' quantities; below the
    filled quantity when the broker kept its fee in the asset, Alpaca crypto)."""
    await session.flush()
    total = await session.scalar(
        select(func.coalesce(func.sum(Fill.qty), 0)).where(Fill.order_id == order.id))
    return Decimal(total)


async def activate_linked(session: AsyncSession, order: Order, *,
                          exit_qty: Decimal | None = None) -> None:
    """Cancel open OCO siblings; release held bracket children as one OCO group. Synthetic
    children (plan 29) stay here, watched by the processor, when the entry went to the
    broker. A synthetic leg final with a partial fill keeps the siblings that protect
    what is left (`_follow_partial`). `exit_qty`: the children are sized to it when they
    exceed it (the position the entry built, net of a fee kept in the asset), floored to
    the instrument's lot."""
    now = datetime.now(UTC)
    if exit_qty is not None:
        exit_qty = floor_to_lot(exit_qty, await position_lot_of(session, order.symbol))
    if order.synthetic and order.status != OrderStatus.filled:
        held = await _held(session, order.portfolio_id, order.symbol)
        await _follow_partial(session, order, held, final=True, now=now)
    else:
        await _cancel_oco_siblings(session, order, now)
    children = list(
        await session.scalars(
            select(Order)
            .where(Order.parent_id == order.id, Order.status == OrderStatus.held)
            .order_by(Order.created_at, Order.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    if children:
        group = next(
            (c.oco_group_id for c in children if c.oco_group_id is not None), uuid.uuid4()
        )
        for child in children:
            child.status = OrderStatus.pending
            child.oco_group_id = group
            child.updated_at = now
            if exit_qty is not None and exit_qty > 0 and (
                    child.qty is not None and child.qty > exit_qty):
                child.qty = exit_qty
            if order.broker_link_id is not None and not child.synthetic:
                # the exits follow the entry to the broker
                child.broker_link_id = order.broker_link_id
                child.broker_status = BrokerState.TO_SEND


def _advance(order: Order, qty: Decimal, price: Decimal, *, final: bool) -> None:
    """Add a fill of `qty` at `price` to the order's progress (weighted average price);
    `filled` once qty is reached or the fill is `final`, else `partially_filled`."""
    with localcontext() as ctx:
        ctx.prec = _PREC
        before = order.filled_qty or Decimal(0)
        total = before + qty
        old_avg = order.avg_fill_price or Decimal(0)
        order.avg_fill_price = price if before == 0 else (
            (old_avg * before + price * qty) / total
        ).quantize(Decimal("1e-18")).normalize()
    order.filled_qty = total
    done = final or (order.qty is not None and total >= order.qty)
    order.status = OrderStatus.filled if done else OrderStatus.partially_filled
    order.updated_at = datetime.now(UTC)


def _cancel_nothing_to_reduce(session: AsyncSession, order: Order) -> None:
    order.status = OrderStatus.canceled
    order.reject_message = NOTHING_TO_REDUCE
    order.updated_at = datetime.now(UTC)
    queue_event(session, "order.canceled", {
        "order_id": order.id, "portfolio_id": order.portfolio_id, "agent_id": order.agent_id,
        "symbol": order.symbol, "by": "system", "reason": NOTHING_TO_REDUCE,
    })


async def _check_status(
    session: AsyncSession, portfolio: Portfolio, reducing: bool, symbol: str
) -> None:
    """I3: portfolio status, kill switch and trading halt, enforced again at fill time."""
    details = {"portfolio_id": str(portfolio.id), "symbol": symbol}
    if portfolio.status == PortfolioStatus.archived:
        raise SMTError(ErrorCode.PORTFOLIO_ARCHIVED, ARCHIVED_MESSAGE, details)
    if portfolio.status == PortfolioStatus.locked:
        raise SMTError(ErrorCode.PORTFOLIO_LOCKED, "portfolio is locked", details)
    if portfolio.status == PortfolioStatus.reduce_only and not reducing:
        raise SMTError(ErrorCode.REDUCE_ONLY, "portfolio is reduce-only", details)
    if not reducing and await is_kill_switch_on(session):
        raise SMTError(
            ErrorCode.KILL_SWITCH_ACTIVE, "trading is halted by the kill switch", details
        )
    if not reducing and (halt := await covering_halt(session, portfolio.id)) is not None:
        raise SMTError(ErrorCode.TRADING_HALTED, halt_message(halt), details)


INDICATIVE_NOTE = "prezzo indicativo"


async def _indicative_option_feed(session: AsyncSession) -> bool:
    """The options data come from Alpaca's free `indicative` feed (spec opzioni §2)."""
    from smtrading.connectors.service import get_connector_config
    from smtrading.marketdata.providers.alpaca_options import DEFAULT_FEED

    try:
        config = await get_connector_config(session, "alpaca_options")
    except Exception:  # noqa: BLE001 - no connector row: the default feed
        config = {}
    return str(config.get("feed") or DEFAULT_FEED) == DEFAULT_FEED


async def execute_fill(
    session: AsyncSession,
    qs: QuoteSource,
    order_id: UUID,
    *,
    quote: Quote | None = None,
    journal_type: JournalType = JournalType.TRADE,
    redis=None,
    fill_qty: Decimal | None = None,
    fill_price: Decimal | None = None,
    source: Literal["sim", "broker"] = "sim",
    final: bool = False,
    fee_override: Decimal | None = None,
    fee_override_ccy: str | None = None,
    progress_qty: Decimal | None = None,
    settlement: AccountSettlement | None = None,
) -> FillResult | None:
    """Fill `order_id` at `quote`; None if the order is no longer fillable (or a
    reduce_only order had nothing to reduce: canceled for a simulated fill, progress
    recorded without a journal for a broker fill).

    `fill_qty`/`fill_price` override the quantity (a partial fill when below what is
    left) and the price (no slippage). A broker fill needs both; `final` marks the
    broker's last fill of an order without qty (notional).

    Ruling R12: a purely reducing fill (close/cover) is never blocked for lack of cash. It
    may take a margin loan even at leverage 1, but only after converting from the base
    currency and then from any other cash currency (FX journal with the usual fx fee).

    `fee_override` (a broker fill whose fee the broker reported, plan 8) replaces the fee
    the rules compute; it is in `fee_override_ccy` (default: the rule's currency). The
    Fill keeps no fee rule then.

    `qs` is wrapped in a MemoQuoteSource (shared if it already is one) and frozen before
    the first journal. `redis`, when given, lets the post-fill valuation fall back to
    cached quotes (I4).

    `progress_qty` (broker fills): what the order's filled quantity grows by when it
    differs from what moves the position (`fill_qty`): Alpaca crypto keeps its fee in the
    coin bought (the position takes the net quantity), and a full exit takes the fee
    residue left here along with what the broker sold. The bracket exits released by the
    fill are sized to the position the order built (never above it).

    `settlement` (a broker fill on an account held in another currency than the
    instrument's, e.g. eToro's USD account): a buy's instrument-currency cost is bought
    with the account currency at the settlement rate in an FX journal before the TRADE, a
    sell's instrument-currency proceeds are sold for it in an FX journal after the TRADE,
    so only the account currency's cash moves, as at the broker. A buy is always settled
    so: an account-currency shortfall (a cent of rounding, a ledger behind the broker) is
    then covered like any other (`_plan_funding`: base currency, then a small loan in
    the account currency), never by a loan in the instrument currency.
    """
    broker = source == "broker"
    if broker and (fill_qty is None or fill_price is None):
        raise ValueError("a broker fill needs fill_qty and fill_price")
    if quote is None and fill_price is None:
        raise ValueError("a simulated fill needs a quote or fill_price")
    qs = MemoQuoteSource.wrap(qs)
    portfolio_id = await session.scalar(select(Order.portfolio_id).where(Order.id == order_id))
    if portfolio_id is None:
        raise SMTError(ErrorCode.NOT_FOUND, "order not found", {"order_id": str(order_id)})
    portfolio = await lock_portfolio(session, portfolio_id)
    order = (
        await session.execute(
            select(Order).where(Order.id == order_id).with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    if order.status not in FILLABLE_STATUSES:
        return None

    instrument = await session.get(Instrument, order.symbol)
    if instrument is None:
        raise SMTError(ErrorCode.SYMBOL_NOT_FOUND, "instrument not found", {"symbol": order.symbol})
    ccy, base, side, symbol = instrument.currency, portfolio.base_currency, order.side, order.symbol

    if fill_price is not None:
        price = fill_price
    else:
        spread = await get_default_spread_bps(session, instrument.asset_class)
        price = fill_price_of(
            order.type, side,
            fair_view(quote, synthesize=instrument.asset_class != AssetClass.us_option),
            limit_price=order.limit_price, slippage_bps=portfolio.slippage_bps,
            default_spread_bps=spread, tick=instrument.tick_size,
        )
    if fill_qty is not None:
        qty = fill_qty
    elif order.qty is not None:
        qty = order.qty - order.filled_qty
    else:
        qty = notional_to_qty(order.notional, price, instrument.lot_size)
    if qty <= 0:
        raise SMTError(ErrorCode.INVALID_ORDER, "nothing left to fill", {"order_id": str(order.id)})
    progress = qty if progress_qty is None else progress_qty  # the order's filled qty grows
    buy = side == OrderSide.buy
    accts = _Accounts(session, portfolio.id)
    held = await accts.balance(symbol, AccountKind.position)
    if order.reduce_only:
        if held == 0 or (held > 0) == buy:
            if broker:  # it happened at the broker: follow it, nothing to journal
                _advance(order, progress, price, final=final)
                if order.status == OrderStatus.filled:
                    await activate_linked(session, order)
                await session.flush()
                return None
            _cancel_nothing_to_reduce(session, order)
            await session.flush()
            return None
        qty = min(qty, abs(held))
        if not broker:
            progress = qty

    rule = resolve_rule(
        await load_rules(session), portfolio_id=portfolio.id,
        asset_class=instrument.asset_class, side=str(side),
    )
    to_rule_ccy = await qs.get_fx_rate(ccy, rule.currency)
    with localcontext() as ctx:
        ctx.prec = _PREC
        notional = quantize_money(qty * price, ccy)
        fee = compute_trade_fee(rule, notional * to_rule_ccy, lots_of(instrument, qty))
    fee_ccy = rule.currency
    fee_rule_id = rule.id
    if fee_override is not None:  # the broker's actual fee
        fee_ccy, fee_rule_id = (fee_override_ccy or rule.currency).upper(), None
        fee = quantize_money(max(fee_override, Decimal(0)), fee_ccy)

    split = _split_fill(held, buy, qty, price, notional, ccy)
    after, close_notional, open_notional = split.after, split.close_notional, split.open_notional
    reducing = split.reducing
    if journal_type != JournalType.LIQUIDATION and not broker:
        await _check_status(session, portfolio, split.reducing, symbol)
        if not split.reducing:  # adds to the position or turns it (a flip)
            await _check_plan(session, portfolio.id, symbol)
    if after < 0 and not buy and not broker:
        await _check_short_allowed(session, portfolio, instrument)

    # Ruling R9: a reducing fill is never blocked by missing fee-currency cash; the fee is
    # converted into the instrument currency and taken out of proceeds/collateral.
    charge, charge_ccy = fee, fee_ccy
    if (
        reducing and fee > 0 and fee_ccy != ccy
        and await accts.balance(fee_ccy, AccountKind.cash) < fee
    ):
        rate = await qs.get_fx_rate(fee_ccy, ccy)
        with localcontext() as ctx:
            ctx.prec = _PREC
            charge, charge_ccy = quantize_money(fee * rate, ccy, rounding=ROUND_UP), ccy
    ccy_charge = charge if charge_ccy == ccy else Decimal(0)

    release = (
        await _plan_release(
            session, accts, portfolio.id, symbol=symbol, ccy=ccy, split=split,
            ccy_charge=ccy_charge,
        )
        if buy and held < 0 else Decimal(0)
    )

    needs: dict[str, Decimal] = defaultdict(Decimal)
    incoming: dict[str, Decimal] = defaultdict(Decimal)
    with localcontext() as ctx:
        ctx.prec = _PREC
        if buy:
            needs[ccy] += notional
        else:
            incoming[ccy] += close_notional
        incoming[ccy] += release
        needs[charge_ccy] += charge
    settle = (settlement if broker and settlement is not None
              and settlement.ccy.upper() != ccy.upper() else None)
    settle_legs: list[_FxLeg] = []
    if settle is not None and buy and needs[ccy] > incoming[ccy]:
        acct_ccy = settle.ccy.upper()
        with localcontext() as ctx:
            ctx.prec = _PREC
            bought = needs[ccy] - incoming[ccy]
            exact = (qty * price + (charge if charge_ccy == ccy else Decimal(0))
                     - incoming[ccy])
            paid = quantize_money(exact * settle.rate, acct_ccy)
            if settle.paid is not None and charge_ccy != ccy and incoming[ccy] == 0:
                paid = quantize_money(settle.paid, acct_ccy)
        settle_legs.append(_FxLeg(src=acct_ccy, ccy=ccy, bought=bought, paid=paid,
                                  fee=Decimal(0)))
        needs[acct_ccy] += paid
        incoming[ccy] += bought
        cash = await accts.balance(acct_ccy, AccountKind.cash)
        if cash + incoming[acct_ccy] < needs[acct_ccy]:
            log.warning("order %s: %s cash %s short of the %s %s of the fill: the rest is "
                        "funded as any shortfall", order.id, acct_ccy, cash, paid, acct_ccy)
    # Ruling R12: a reducing fill may also sell any other cash currency, then borrow.
    other_sources = sorted(
        c for c, bal in (await get_cash_balances(session, portfolio.id)).items()
        if bal > 0 and c not in (base, ccy)
    ) if reducing else []
    legs, borrow = await _plan_funding(
        qs, accts, rule=rule, base=base,
        may_borrow=portfolio.leverage > 1 or reducing or broker,
        other_sources=other_sources, needs=dict(needs), incoming=dict(incoming),
    )

    check_power = not reducing and not broker
    if check_power:  # the post-fill valuation needs quotes and fx rates (I2)
        await prefetch_portfolio(session, qs, portfolio.id, symbols=[symbol])
    qs.freeze()  # chain lock from here to commit: no more provider calls

    fill_id = uuid.uuid4()
    journals: list[Journal] = []
    post = {
        "author_type": "system", "author_id": order.agent_id,
        "order_id": order.id, "fill_id": fill_id,
    }
    if (source == "sim" and instrument.asset_class == AssetClass.us_option
            and await _indicative_option_feed(session)):
        post["reason"] = INDICATIVE_NOTE
    if legs:  # first: they may fund the account currency the settlement pays from
        journals.append(await post_journal(
            session, type=JournalType.FX, lines=await _fx_lines(accts, legs), **post,
        ))
    if settle_legs:
        lines = await _fx_lines(accts, settle_legs)
        # an account-currency shortfall is borrowed before the conversion pays it
        if (short := borrow.pop(settle.ccy.upper(), None)) is not None:
            short = quantize_money(short, settle.ccy.upper(), rounding=ROUND_UP)
            lines = [
                LineSpec(await accts.id(settle.ccy.upper(), AccountKind.margin_loan),
                         short.copy_negate()),
                LineSpec(await accts.id(settle.ccy.upper(), AccountKind.cash), short),
                *lines,
            ]
        journals.append(await post_journal(
            session, type=JournalType.FX, lines=lines,
            **{**post, "reason": settle.reason()},
        ))

    qty_delta = qty if buy else qty.copy_negate()  # into the position
    lines = [
        LineSpec(await accts.id(symbol, AccountKind.position), qty_delta, price, ccy),
        LineSpec(
            await accts.id(symbol, AccountKind.system_equity, system=True),
            qty_delta.copy_negate(),
        ),
    ]
    if release > 0:
        lines += [
            LineSpec(await accts.id(ccy, AccountKind.collateral), release.copy_negate()),
            LineSpec(await accts.id(ccy, AccountKind.cash), release),
        ]
    # buy: cash[ccy] pays the whole notional; sell: the closed long's proceeds go to cash,
    # the short's proceeds to collateral
    flows = (
        [(AccountKind.cash, notional.copy_negate())] if buy
        else [(AccountKind.cash, close_notional), (AccountKind.collateral, open_notional)]
    )
    for kind, amount in flows:
        if amount != 0:
            lines += [
                LineSpec(await accts.id(ccy, kind), amount),
                LineSpec(
                    await accts.id(ccy, AccountKind.system_equity, system=True),
                    amount.copy_negate(),
                ),
            ]
    if charge > 0:
        lines += [
            LineSpec(await accts.id(charge_ccy, AccountKind.cash), charge.copy_negate()),
            LineSpec(await accts.id(charge_ccy, AccountKind.system_fees, system=True), charge),
        ]
    for loan_ccy, amount in sorted(borrow.items()):
        amount = quantize_money(amount, loan_ccy, rounding=ROUND_UP)
        lines += [
            LineSpec(await accts.id(loan_ccy, AccountKind.margin_loan), amount.copy_negate()),
            LineSpec(await accts.id(loan_ccy, AccountKind.cash), amount),
        ]
    repay = Decimal(0)
    if close_notional > 0 and not buy:
        debt = await accts.balance(ccy, AccountKind.margin_loan)
        with localcontext() as ctx:
            ctx.prec = _PREC
            net = close_notional - ccy_charge
            repay = min(net, debt.copy_negate()) if debt < 0 else Decimal(0)
        if repay > 0:
            lines += [
                LineSpec(await accts.id(ccy, AccountKind.cash), repay.copy_negate()),
                LineSpec(await accts.id(ccy, AccountKind.margin_loan), repay),
            ]
    trade = await post_journal(
        session, type=journal_type, lines=lines,
        allow_negative=frozenset({AccountKind.position}) if after < 0 else frozenset(),
        **post,
    )
    journals.append(trade)
    if settle is not None and not buy and close_notional > 0:
        # the proceeds credited in the instrument currency, sold for the account currency
        acct_ccy = settle.ccy.upper()
        with localcontext() as ctx:
            ctx.prec = _PREC
            credited = close_notional - ccy_charge - repay
            exact = split.close_qty * price - ccy_charge - repay
            got = quantize_money(exact * settle.rate, acct_ccy)
        if credited > 0 and got > 0:
            journals.append(await post_journal(
                session, type=JournalType.FX,
                lines=await _fx_lines(accts, [_FxLeg(src=ccy, ccy=acct_ccy, bought=got,
                                                     paid=credited, fee=Decimal(0))]),
                **{**post, "reason": settle.reason()},
            ))

    position = await upsert_position(session, portfolio.id, symbol, side, qty, price)

    # Exposure-increasing fills must leave buying power >= 0 (raw, Ruling R8); reducing
    # fills are never blocked; broker fills already happened.
    if check_power:
        valuation = await value_portfolio(session, qs, portfolio.id, redis=redis)
        # a stale option blocks only option fills (spec opzioni §7)
        stale = [s for s in valuation.stale_symbols
                 if instrument.asset_class == AssetClass.us_option
                 or s not in valuation.stale_option_symbols]
        if stale:  # retryable: the processor leaves the order resting
            raise SMTError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                "valuation uses cached quotes for " + ", ".join(stale),
                {"portfolio_id": str(portfolio.id), "symbol": symbol},
            )
        if valuation.buying_power_raw < 0:
            raise _no_buying_power(
                "buying power exceeded", buying_power_raw=valuation.buying_power_raw
            )

    fill = Fill(
        id=fill_id, order_id=order.id, portfolio_id=portfolio.id, symbol=symbol, side=side,
        qty=qty, price=price,
        quote_bid=quote.bid if quote else None, quote_ask=quote.ask if quote else None,
        quote_last=quote.last if quote else None, quote_ts=quote.ts if quote else None,
        source=source, fee_amount=charge, fee_currency=charge_ccy, fee_rule_id=fee_rule_id,
        journal_id=trade.id,
    )
    session.add(fill)
    _advance(order, progress, price, final=final or fill_qty is None)
    if order.status == OrderStatus.filled:
        released = await _released_exits(session, order)  # active since a partial fill
        await activate_linked(
            session, order,
            exit_qty=None if progress_qty is None else await credited_qty(session, order))
        await _cover_filled_part(session, order, released)
    elif order.synthetic:  # plan 29 (A): its siblings follow what is left
        await _follow_partial(session, order, after, final=False, now=datetime.now(UTC))
    if order.status == OrderStatus.partially_filled:
        await _cover_filled_part(session, order, None)
    if held != 0 and position.qty == 0:  # flat: no exit is left to protect anything
        await _cancel_orphan_exits(session, order, datetime.now(UTC))
    await session.flush()

    queue_event(
        session,
        "order.filled" if order.status == OrderStatus.filled else "order.partially_filled",
        {
            "order_id": order.id, "fill_id": fill.id, "portfolio_id": portfolio.id,
            "agent_id": order.agent_id, "symbol": symbol, "side": side, "qty": qty,
            "price": price, "notional": notional, "currency": ccy, "fee": charge,
            "fee_currency": charge_ccy, "position_qty": position.qty,
            "filled_qty": order.filled_qty, "avg_price": order.avg_fill_price,
            "source": source,
        },
    )
    if held == 0 and position.qty != 0:
        queue_track(session, symbol, "positions")
    elif held != 0 and position.qty == 0:
        queue_untrack(session, symbol, "positions")
    return FillResult(order=order, fill=fill, journals=journals)


async def write_off_dust(session: AsyncSession, order: Order) -> bool:
    """Alpaca crypto: close here a long residue the broker account does not hold (its
    fee in the coin took it, BrokerSync): the sell `order` fills its remaining quantity
    (clamped to the position) at the position's average price, with that whole value as
    its fee (the broker kept it): no cash moves, the position and the strategy trades
    close. False (nothing done) without a long position. Caller holds the portfolio
    lock; no quotes needed."""
    accts = _Accounts(session, order.portfolio_id)
    held = await accts.balance(order.symbol, AccountKind.position)
    remaining = None if order.qty is None else order.qty - (order.filled_qty or Decimal(0))
    if held <= 0 or order.side != OrderSide.sell:
        return False
    qty = held if remaining is None else min(held, remaining)
    price = await session.scalar(select(Position.avg_price).where(
        Position.portfolio_id == order.portfolio_id, Position.symbol == order.symbol))
    instrument = await session.get(Instrument, order.symbol)
    if qty <= 0 or price is None or price <= 0 or instrument is None:
        return False
    ccy = instrument.currency
    with localcontext() as ctx:
        ctx.prec = _PREC
        value = quantize_money(qty * price, ccy)
    fill_id = uuid.uuid4()
    lines = [
        LineSpec(await accts.id(order.symbol, AccountKind.position), qty.copy_negate(),
                 price, ccy),
        LineSpec(await accts.id(order.symbol, AccountKind.system_equity, system=True), qty),
    ]
    if value > 0:
        lines += [
            LineSpec(await accts.id(ccy, AccountKind.system_fees, system=True), value),
            LineSpec(await accts.id(ccy, AccountKind.system_equity, system=True),
                     value.copy_negate()),
        ]
    trade = await post_journal(
        session, type=JournalType.TRADE, lines=lines, author_type="system",
        author_id=order.agent_id, order_id=order.id, fill_id=fill_id,
        reason="fee residue",
    )
    position = await upsert_position(session, order.portfolio_id, order.symbol,
                                     OrderSide.sell, qty, price)
    fill = Fill(
        id=fill_id, order_id=order.id, portfolio_id=order.portfolio_id, symbol=order.symbol,
        side=OrderSide.sell, qty=qty, price=price, source="broker", fee_amount=value,
        fee_currency=ccy, fee_rule_id=None, journal_id=trade.id,
    )
    session.add(fill)
    _advance(order, qty, price, final=True)
    await activate_linked(session, order)
    if position.qty == 0:
        await _cancel_orphan_exits(session, order, datetime.now(UTC))
    await session.flush()
    queue_event(session, "order.filled", {
        "order_id": order.id, "fill_id": fill.id, "portfolio_id": order.portfolio_id,
        "agent_id": order.agent_id, "symbol": order.symbol, "side": OrderSide.sell,
        "qty": qty, "price": price, "notional": value, "currency": ccy, "fee": value,
        "fee_currency": ccy, "position_qty": position.qty, "filled_qty": order.filled_qty,
        "avg_price": order.avg_fill_price, "source": "broker",
    })
    if position.qty == 0:
        queue_untrack(session, order.symbol, "positions")
    return True
