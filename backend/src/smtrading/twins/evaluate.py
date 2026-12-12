"""One evaluation of a twin on one market and day (the worker job «twins» calls it).

Strategies (`plans`): the CEO's approved strategies of the original, as `signals.service`
resolves them (`approved_strategies`: approvata / modificata, a later sospesa / revocata /
respinta removes it), on daily bars only (`1d`: the twin trades closed daily bars), of a
type the backtester knows, with valid parameters (the backtest execution settings such as
`slippage_bps` are not entry rules). Anything else is listed in the notes and not traded.

Rules: the backtester's (`backtest.strategies.signals`, the same indicators, thresholds,
filters and the donchian ATR stop, all evaluated at the close) on the day's closed bar; a
signal executes at the next session's open, as in the backtest: a market order placed
after the close is `queued` by the order engine and filled at the open (CRYPTO, always
open: at once). buy_and_hold enters once and holds. Long only, one position per symbol;
the strategy that opened a position (the ref in its order's client_order_id) is the only
one that closes it on its sell signal.

Size: as the backtester, the capital split equally (here the twin's equity over every
(strategy, symbol) of the plans), the largest whole number of lots affordable net of the
twin's fee rule (copied from the original), at the close (or the quote's ask when higher:
the engine checks the cash at it) plus the twin's slippage (the original's, the same the
engine fills the twin's orders at), within the
free cash (cash less the open buy orders) minus CASH_BUFFER for the gap to the open, the
original's risk profile caps (max_position_pct of the equity, max_order_notional_eur) and
then the engine's own pre-trade check (a refusal is stored as `rejected`, as any order).

Changes: a position whose strategy is no longer among the plans (suspended, revoked,
rejected, moved to another portfolio, no longer daily) is closed at the next session: on
every pass while its market is closed (`close_stale_positions`), else by the day's
evaluation; its entries still waiting for the open are canceled (`cancel_stale_entries`,
every pass). A day skipped (worker down) is replayed: the last buy or sell signal since
the last evaluated day counts (`signal`).

Idempotency: the (twin, market, day) is claimed in `job_runs` in the same transaction as
the orders (a restart, or a second worker, never places them twice), and every order has
a client_order_id per (day, side, symbol, strategy)."""

import logging
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.backtest import strategies
from smtrading.backtest.engine import _affordable_lots
from smtrading.common.errors import SMTError
from smtrading.engine.models import OPEN_STATUSES, Order, OrderSide, OrderStatus, OrderType
from smtrading.engine.quotesource import QuoteSource
from smtrading.engine.service import (
    PlaceOrderRequest,
    cancel_order,
    close_position,
    place_order,
)
from smtrading.fees.resolver import load_rules, resolve_rule
from smtrading.instruments.market_hours import local_date, market_status
from smtrading.instruments.models import Instrument
from smtrading.instruments.service import floor_to_lot
from smtrading.jobs.runs import run_job_once
from smtrading.marketdata.types import Bar
from smtrading.portfolios.models import Portfolio
from smtrading.positions.models import Position
from smtrading.risk.profiles import effective_risk_profile
from smtrading.signals.service import EXECUTION_KEYS, Approved
from smtrading.twins.core import JOB, SOURCE, coid, coid_ref, run_key, same_ref
from smtrading.valuation.service import value_portfolio

log = logging.getLogger("smtrading.twins")

DAILY = "1d"
CASH_BUFFER = Decimal("0.02")  # the open can gap up: 2% of the budget kept aside
_BPS = Decimal(10_000)
EUR = "EUR"


LAB = "lab"  # a Laboratorio trial's plan: its signals are the nightly ones (`stored`), not computed here


@dataclass(frozen=True)
class Plan:
    """An approved strategy the twin trades (also a Laboratorio trial: type LAB, `stored` the nightly signals
    to act on in this evaluation, symbol -> buy | sell | hold, `stop_pct` its declared stop)."""
    ref: str
    name: str
    type: str
    params: dict
    symbols: tuple[str, ...]
    stored: tuple[tuple[str, str], ...] = ()
    stop_pct: Decimal | None = None


@dataclass
class Outcome:
    twin: str
    market: str
    day: date
    entries: list[str] = field(default_factory=list)
    exits: list[str] = field(default_factory=list)
    canceled: list[str] = field(default_factory=list)
    refused: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {"twin": self.twin, "market": self.market, "day": self.day.isoformat(),
                "entries": self.entries, "exits": self.exits, "canceled": self.canceled,
                "refused": self.refused, "notes": self.notes}


def plans_for(approved: Iterable[Approved], original_id) -> tuple[list[Plan], list[str]]:
    """(the strategies the twin of `original_id` trades, by ref; the notes on the approved
    ones it cannot trade)."""
    plans, notes = [], []
    for a in approved:
        if original_id not in {p.id for p in a.portfolios}:
            continue
        label = f"«{a.name}» ({a.ref})"
        if a.type is None or a.params is None or a.timeframe is None or not a.symbols:
            notes.append(f"{label}: dati incompleti, non usata")
            continue
        if a.timeframe != DAILY:
            notes.append(f"{label}: barre {a.timeframe}, il gemello usa solo quelle "
                         "giornaliere")
            continue
        if a.type not in strategies.STRATEGIES:
            notes.append(f"{label}: tipo {a.type} non supportato dalle prove sullo storico")
            continue
        try:
            params = strategies.validate_params(
                a.type, {k: v for k, v in a.params.items() if k not in EXECUTION_KEYS})
        except SMTError:
            notes.append(f"{label}: parametri non validi, non usata")
            continue
        plans.append(Plan(ref=a.ref, name=a.name, type=a.type, params=params,
                          symbols=tuple(a.symbols)))
    plans.sort(key=lambda p: p.ref)
    return plans, notes


def need_bars(plan: Plan) -> int:
    return 1 if plan.type == LAB else strategies.min_bars(plan.type, plan.params)


MAX_REPLAY_BARS = 10


def signal(plan: Plan, bars: list[Bar], since: int = 1) -> str:
    """The backtester's signal of the last closed bar: buy | sell | hold. With `since` > 1
    (days skipped since the last evaluation: a worker down, a missed window) the last
    buy or sell among the last `since` bars (at most MAX_REPLAY_BARS): a one-bar exit or
    entry of a skipped day is not lost."""
    if plan.type in strategies.IMMEDIATE:
        return "buy"  # buy_and_hold: enter (once, see `evaluate`) and hold
    if plan.type == LAB:
        raise ValueError("a LAB plan's signal is per symbol: signal_of")
    if len(bars) < need_bars(plan):
        return "hold"
    sigs = strategies.signals(bars, plan.type, plan.params)
    for s in reversed(sigs[-max(1, min(since, MAX_REPLAY_BARS)):]):
        if s != "hold":
            return s
    return "hold"


def signal_of(plan: Plan, symbol: str, bars: list[Bar], since: int = 1) -> str:
    """`signal`, or for a LAB plan its stored nightly signal of `symbol` (none: hold)."""
    if plan.type == LAB:
        return dict(plan.stored).get(symbol, "hold")
    return signal(plan, bars, since)


@dataclass
class _Book:
    """What the twin holds and has asked for, read once per evaluation."""
    held: dict[str, Decimal]  # symbol -> qty > 0
    owner: dict[str, tuple[str | None, str | None]]  # symbol -> (ref, client_order_id)
    open_buys: dict[str, list[Order]]  # symbol -> resting buy entries
    open_sells: set[str]  # symbols with a resting sell (an exit waiting for the open), protective stops apart
    entered: set[tuple[str, str]]  # (ref, symbol) ever filled (buy_and_hold enters once)
    coids: set[str]
    stops: dict[str, list[Order]] = field(default_factory=dict)  # symbol -> resting protective stops (LAB)


async def _book(session: AsyncSession, twin_id) -> _Book:
    held = {p.symbol: p.qty for p in await session.scalars(
        select(Position).where(Position.portfolio_id == twin_id, Position.qty > 0))}
    owner: dict[str, tuple[str | None, str | None]] = {}
    open_buys: dict[str, list[Order]] = {}
    open_sells: set[str] = set()
    entered: set[tuple[str, str]] = set()
    coids: set[str] = set()
    stops: dict[str, list[Order]] = {}
    for o in await session.scalars(
            select(Order).where(Order.portfolio_id == twin_id)
            .order_by(Order.created_at, Order.id)):
        if o.client_order_id:
            coids.add(o.client_order_id)
        if o.side != OrderSide.buy or o.reduce_only:
            if o.side == OrderSide.sell and o.status in OPEN_STATUSES:
                if o.type == OrderType.stop:
                    stops.setdefault(o.symbol, []).append(o)
                else:
                    open_sells.add(o.symbol)
            continue
        ref = coid_ref(o.client_order_id)
        if o.status in OPEN_STATUSES:
            open_buys.setdefault(o.symbol, []).append(o)
        if o.filled_qty and o.filled_qty > 0:
            owner[o.symbol] = (ref, o.client_order_id)  # the latest filled entry
            if ref is not None:
                entered.add((ref, o.symbol))
    return _Book(held, owner, open_buys, open_sells, entered, coids, stops)


async def _cancel_stops(session: AsyncSession, twin: Portfolio, book: _Book, sym: str) -> None:
    """Cancel the symbol's protective stops before another exit (else they would sell twice)."""
    for o in book.stops.pop(sym, []):
        try:
            await cancel_order(session, o.id, by=SOURCE)
        except SMTError as e:
            log.warning("twin %s: stop %s not canceled: %s", twin.name, o.id, e.message)


def _owned_by(book: _Book, symbol: str, plan: Plan) -> bool:
    ref, full = book.owner.get(symbol, (None, None))
    return same_ref(ref, plan.ref, full)


def _managing(book: _Book, symbol: str, plans: list[Plan]) -> Plan | None:
    return next((p for p in plans if symbol in p.symbols and _owned_by(book, symbol, p)),
                None)


async def cancel_stale_entries(session: AsyncSession, twin: Portfolio,
                               plans: list[Plan]) -> list[str]:
    """Cancel the twin's buy entries still waiting (e.g. for the open) whose strategy is
    no longer among the plans (or no longer has that symbol); returns their symbols."""
    out = []
    for o in await session.scalars(
            select(Order).where(Order.portfolio_id == twin.id, Order.side == OrderSide.buy,
                                Order.reduce_only.is_(False),
                                Order.status.in_(OPEN_STATUSES)).order_by(Order.created_at)):
        ref = coid_ref(o.client_order_id)
        if ref is None:
            continue
        if any(o.symbol in p.symbols and same_ref(ref, p.ref, o.client_order_id)
               for p in plans):
            continue
        try:
            await cancel_order(session, o.id, by=SOURCE)
            out.append(o.symbol)
        except SMTError as e:
            log.warning("twin %s: entry %s not canceled: %s", twin.name, o.id, e.message)
    return out


async def close_stale_positions(session: AsyncSession, qs: QuoteSource, twin: Portfolio,
                                plans: list[Plan], now: datetime) -> list[str]:
    """Close, for the next session, the twin's positions whose strategy is no longer
    among the plans (suspended, revoked...), on markets closed now: the exit is queued at
    once (one per day: client_order_id of the local day) instead of waiting for the next
    evaluation, a session later. On an open market the close's evaluation queues it."""
    book = await _book(session, twin.id)
    out = []
    for sym in sorted(s for s in book.held if s not in book.open_sells):
        if _managing(book, sym, plans) is not None:
            continue
        instr = await session.get(Instrument, sym)
        if instr is None or market_status(instr.market, now).is_open:
            continue
        ref, _ = book.owner.get(sym, (None, None))
        key = coid(local_date(instr.market, now), "sell", sym, ref or "senza-strategia")
        if key in book.coids:
            continue
        await _cancel_stops(session, twin, book, sym)
        try:
            await close_position(session, qs, twin.id, sym, source=SOURCE,
                                 client_order_id=key, now=now)
            out.append(sym)
        except SMTError as e:
            log.warning("twin %s: %s not closed: %s", twin.name, sym, e.message)
    return out


async def _fx(qs: QuoteSource, ccy: str) -> Decimal:
    return Decimal(1) if ccy == EUR else await qs.get_fx_rate(ccy, EUR)


async def _last_price(qs: QuoteSource, sym: str) -> Decimal | None:
    """The quote's ask (else last): the engine checks the cash at it when the order is
    placed, and the open is nearer to it than to the close."""
    try:
        q = (await qs.get_quotes([sym])).get(sym)
    except SMTError:
        return None
    return (q.ask or q.last) if q is not None else None


async def _reserved_eur(session: AsyncSession, qs: QuoteSource, book: _Book,
                        closes: dict[str, Decimal]) -> Decimal:
    """What the twin's resting buys (any market) will take from the cash, roughly
    (qty × price in EUR, at each instrument's own currency)."""
    total = Decimal(0)
    for sym, orders in book.open_buys.items():
        instr = await session.get(Instrument, sym)
        for o in orders:
            left = (o.qty or Decimal(0)) - (o.filled_qty or Decimal(0))
            price = o.limit_price or closes.get(sym) or await _last_price(qs, sym)
            if price is None or left <= 0:
                continue
            total += left * price * (await _fx(qs, instr.currency) if instr else 1)
    return total


async def evaluate(
    session: AsyncSession, qs: QuoteSource, twin: Portfolio, original: Portfolio,
    market: str, day: date, *, plans: list[Plan], bars: dict[str, list[Bar]],
    instruments: dict[str, Instrument], now: datetime, notes: Iterable[str] = (),
    since: dict[str, int] | None = None,
) -> Outcome | None:
    """Evaluate `twin` on `market` for `day` (the caller's transaction: it commits).
    `bars`: the symbols of the market with the day's closed bar (the others are left out
    and named in the notes by the caller); `since`: per symbol, the bars since the last
    evaluated day (default 1, `signal`). None when (twin, market, day) was already done."""
    since = since or {}
    if not await run_job_once(session, JOB, run_key(twin.id, market, day)):
        return None
    out = Outcome(twin.name, market, day, notes=list(notes))
    book = await _book(session, twin.id)
    in_market = {s for s, i in instruments.items() if i.market == market}

    # 1. exits: the owning strategy's sell signal, or a strategy no longer approved
    for sym in sorted(s for s in book.held if s in in_market and s not in book.open_sells):
        plan = _managing(book, sym, plans)
        if plan is None:
            ref, _ = book.owner.get(sym, (None, None))
            await _cancel_stops(session, twin, book, sym)
            await _close(session, qs, twin, sym, day, ref or "senza-strategia", now, out,
                         "strategia non più approvata")
        elif ((sym in bars or plan.type == LAB)  # a stored signal needs no bar
              and signal_of(plan, sym, bars.get(sym, []), since.get(sym, 1)) == "sell"):
            await _cancel_stops(session, twin, book, sym)
            await _close(session, qs, twin, sym, day, plan.ref, now, out,
                         f"segnale d'uscita di {plan.ref}")

    # 2. entries: a buy signal on a symbol the twin is flat on and not already buying
    slots = sum(len(p.symbols) for p in plans) or 1
    candidates = []
    taken: set[str] = set()
    for plan in plans:
        for sym in plan.symbols:
            if sym not in in_market or (sym not in bars and plan.type != LAB) or sym in taken:
                continue
            if sym in book.held or book.open_buys.get(sym):
                continue
            if plan.type in strategies.IMMEDIATE and (plan.ref, sym) in book.entered:
                continue
            if signal_of(plan, sym, bars.get(sym, []), since.get(sym, 1)) == "buy":
                candidates.append((plan, sym))
                taken.add(sym)
    if candidates:
        await _enter(session, qs, twin, original, day, candidates, slots, book, bars,
                     instruments, now, out)
    log.info("twin evaluation: %s", out.as_dict())
    return out


async def _close(session: AsyncSession, qs: QuoteSource, twin: Portfolio, sym: str,
                 day: date, ref: str, now: datetime, out: Outcome, why: str) -> None:
    key = coid(day, "sell", sym, ref)
    try:
        await close_position(session, qs, twin.id, sym, source=SOURCE, client_order_id=key,
                             now=now)
        out.exits.append(f"{sym} ({why})")
    except SMTError as e:
        out.refused.append(f"uscita {sym}: {e.message}")


async def _enter(session: AsyncSession, qs: QuoteSource, twin: Portfolio, original: Portfolio,
                 day: date, candidates: list[tuple[Plan, str]], slots: int, book: _Book,
                 bars: dict[str, list[Bar]], instruments: dict[str, Instrument],
                 now: datetime, out: Outcome) -> None:
    valuation = await value_portfolio(session, qs, twin.id)
    equity = valuation.equity_raw
    closes = {s: b[-1].close for s, b in bars.items() if b}
    free = valuation.cash_eur - await _reserved_eur(session, qs, book, closes)
    profile = await effective_risk_profile(session, original)
    cap = equity / slots
    if profile is not None and profile.max_position_pct:
        cap = min(cap, equity * profile.max_position_pct / 100)
    if profile is not None and profile.max_order_notional_eur:
        cap = min(cap, profile.max_order_notional_eur)
    rules = await load_rules(session)
    for plan, sym in candidates:
        instr = instruments[sym]
        key = coid(day, "buy", sym, plan.ref)
        if key in book.coids:
            continue
        budget_eur = min(cap, free) * (1 - CASH_BUFFER)
        if budget_eur <= 0:
            out.refused.append(f"entrata {sym}: liquidità esaurita")
            continue
        fx = await _fx(qs, instr.currency)
        quote = await _last_price(qs, sym)
        known = [p for p in (closes.get(sym), quote) if p]
        if not known:  # a LAB signal on a symbol without the day's bar and without a quote
            out.refused.append(f"entrata {sym}: prezzo non disponibile")
            continue
        base = max(known)
        price = base * (1 + Decimal(twin.slippage_bps or 0) / _BPS)
        lot = instr.lot_size if instr.lot_size and instr.lot_size > 0 else Decimal(1)
        try:
            rule = resolve_rule(rules, portfolio_id=twin.id, asset_class=instr.asset_class,
                                side="buy")
        except SMTError as e:
            out.refused.append(f"entrata {sym}: {e.message}")
            continue
        lots = _affordable_lots(budget_eur / fx, price, lot, rule)
        qty = floor_to_lot(lots * lot, lot)
        if qty <= 0:
            out.refused.append(f"entrata {sym}: la quota non compra un lotto")
            continue
        req = PlaceOrderRequest(portfolio_id=twin.id, symbol=sym, side=OrderSide.buy,
                                type=OrderType.market, qty=qty, client_order_id=key,
                                source=SOURCE)
        try:
            order = await place_order(session, qs, req, now=now)
        except SMTError as e:
            out.refused.append(f"entrata {sym}: {e.message}")
            continue
        if order.status != OrderStatus.rejected:
            free -= qty * price * fx
            out.entries.append(f"{sym} × {qty} ({plan.ref})")
