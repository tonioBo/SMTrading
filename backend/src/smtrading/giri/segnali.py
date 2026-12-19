"""The entry signals the Portfolio Manager already saw (owner 18/12/2026): an entry signal starts a check run
only when it is new. On 17/12 the same signal started six runs in a row.

Seen: the latest run of the PM of the same Rome day that started, is not `fallito`, listed the signal (the same
portfolio, strategy and symbol, `controlli.segnali_ingresso`) and has its own Paperclip execution in a fresh copy
of the reader. All the runs of the day count, not the last one only: a signal that goes away and comes back within
the day is still the one seen. The first run of the day and the fixed-time ones read no signals: they list none,
so they saw none.

A seen signal is new again (`why_new`) when:
- a place was freed in its portfolio: a symbol that held a place then (a position of at least one lot, or a
  resting entry order) does not hold one now. The number of places has no field of its own (the CEO's
  allocations write it in many ways, the rest is risk), so the places TAKEN are compared, by symbol and not by
  number: one freed and taken by another symbol counts too. A larger allocation is a feed event, a reason itself;
- the price (`last` of the signals answer, the one the PM reads) moved by more than one expected deviation from
  the price of the run that saw it: the standard deviation of the last DEVIATION_DAYS daily returns, from the
  daily bars in the database (`bars_1d`): no provider, model or Sestante call. The ATR was left out: it also
  holds each day's range, so it is wider and would skip more;
- the Rome day is another one (only the same day's runs are read);
- its market closes within the hour (`last_hour`): the PM proposes its entries in the last hour before the close of
  the day, whatever it saw before (its instructions, «Finestra pre-chiusura»). On most days those are the 17:05 and
  21:05 runs, which always start; on a half day (24/12: New York closes at 19:00 Rome, Paris at 14:05) and in the
  weeks when only one side has changed the clocks it is an hourly one.
Anything missing (price, deviation, places, a row written before these fields) → new."""

import statistics
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from itertools import pairwise
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.giri.routines import TZ
from smtrading.giri.vista import execution_failed, execution_of
from smtrading.instruments.market_hours import CALENDARS, local_date, session_on
from smtrading.instruments.models import Instrument

DEVIATION_DAYS = 20
BARS_MAX_AGE = timedelta(days=7)  # the last daily bar: a long weekend, not a symbol no longer followed
LAST_HOUR = timedelta(hours=1)
JUMP = Decimal("0.2")  # a daily return beyond it is a split or a seam between providers, or makes σ useless


@dataclass(frozen=True)
class Seen:
    at: str  # HH:MM, Rome
    price: Decimal | None
    occupied: frozenset[str] | None


def price_of(v: Any) -> Decimal | None:
    try:
        d = Decimal(str(v)) if v is not None else None
    except (ArithmeticError, ValueError):
        return None
    return d if d is not None and d.is_finite() and d > 0 else None


def seen_in(rows: Iterable[tuple[str, datetime, Any]], executions: list[dict[str, Any]] | None) -> dict[str, Seen]:
    """Signal key -> the latest run that saw it. `rows`: (routine id, fire, controlli) of the day's started runs;
    `executions`: Paperclip's, None when not known (nothing is known to have been seen)."""
    out: dict[str, Seen] = {}
    if executions is None:
        return out
    for routine_id, fire, controlli in sorted(rows, key=lambda r: r[1], reverse=True):
        keys = (controlli or {}).get("segnali_ingresso") or []
        if not keys:
            continue
        e = execution_of(routine_id, fire, executions)
        if e is None or execution_failed(e):
            continue
        entries, places = controlli.get("ingressi") or {}, controlli.get("posti_occupati") or {}
        for key in keys:
            if key in out:
                continue
            taken = places.get(key.split(":", 1)[0])
            out[key] = Seen(fire.astimezone(ZoneInfo(TZ)).strftime("%H:%M"),
                            price_of((entries.get(key) or {}).get("prezzo")),
                            frozenset(taken) if isinstance(taken, list) else None)
    return out


def why_new(seen: Seen | None, price: Decimal | None, occupied: Iterable[str] | None,
            deviation: Decimal | None) -> str | None:
    """Why the signal is new (None: already seen)."""
    if seen is None:
        return "mai visto"
    if seen.occupied is None or occupied is None:
        return "dati mancanti"
    if seen.occupied - set(occupied):
        return "posto liberato"
    if seen.price is None or price is None or deviation is None or deviation <= 0:
        return "dati mancanti"
    return "prezzo mosso" if abs(price / seen.price - 1) > deviation else None


def last_hour(market: str, now: datetime) -> bool:
    """Whether `market` is open and closes within the hour (never for crypto and currencies)."""
    if market not in CALENDARS:
        return False
    session = session_on(market, local_date(market, now))
    return session is not None and session[0] <= now < session[1] <= now + LAST_HOUR


async def markets(session: AsyncSession, symbols: Iterable[str]) -> dict[str, str]:
    rows = await session.execute(select(Instrument.symbol, Instrument.market).where(Instrument.symbol.in_(set(symbols))))
    return {symbol: market for symbol, market in rows.all()}


def expected_deviation(closes: list[tuple[date, Decimal]], today: date) -> Decimal | None:
    """The standard deviation of the last DEVIATION_DAYS daily returns, as a share; None when it cannot be told."""
    last = closes[-(DEVIATION_DAYS + 1):]
    if len(last) <= DEVIATION_DAYS or today - last[-1][0] > BARS_MAX_AGE or any(c <= 0 for _, c in last):
        return None
    returns = [b / a - 1 for (_, a), (_, b) in pairwise(last)]
    if any(abs(r) > JUMP for r in returns):
        return None
    return statistics.stdev(returns) or None


async def read_deviation(session: AsyncSession, symbol: str, now: datetime) -> Decimal | None:
    from smtrading.storico import store

    midnight = now.astimezone(ZoneInfo("UTC")).replace(hour=0, minute=0, second=0, microsecond=0)
    bars = await store.read_bars(session, symbol, "1d", midnight - timedelta(days=60), midnight)
    return expected_deviation([(store.day_of(b.ts), b.close) for b in bars], now.date())


async def occupied_places(session: AsyncSession, pids: list) -> dict[str, list[str]]:
    """Portfolio id -> the symbols that take a place: positions of at least one lot and resting entries."""
    from smtrading.engine.models import FILLABLE_STATUSES, Order
    from smtrading.positions.models import Position, holds_a_lot

    out: dict[str, set[str]] = {str(p): set() for p in pids}
    held = select(Position.portfolio_id, Position.symbol).where(Position.portfolio_id.in_(pids), holds_a_lot())
    resting = select(Order.portfolio_id, Order.symbol).where(
        Order.portfolio_id.in_(pids), Order.status.in_(FILLABLE_STATUSES), Order.reduce_only.is_(False),
        Order.oco_group_id.is_(None), Order.role.is_(None) | (Order.role == "entry"))
    for query in (held, resting):
        for pid, symbol in (await session.execute(query)).all():
            out[str(pid)].add(symbol)
    return {p: sorted(s) for p, s in out.items()}
