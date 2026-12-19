"""The entry signals the Portfolio Manager already saw (owner 18/12/2026): an entry signal starts a check run
only when it is new. On 17/12 the same signal started six runs in a row.

Seen: the latest run of the PM of the same Rome day that started, is not `fallito`, listed the signal (the same
portfolio, strategy and symbol, `controlli.segnali_ingresso`), has its own Paperclip execution `done` in a fresh copy
of the reader, and in which the PM really read the signals: between the fire and the close of the execution the
register of the MCP calls holds a get_active_signals of the PM on that portfolio that gave them (`signal_reads`).
The PM's instructions allow a quick exit on get_snapshot alone (17/12, 10:05 and 19:05): such a run saw nothing.
What the answer held is not stored: the read is proven, not its content. All the runs of the day count, not the last one only: a signal that goes away and comes back within
the day is still the one seen. The first run of the day and the fixed-time ones read no signals: they list none,
so they saw none.

A seen signal is new again (`why_new`) when:
- a place was freed in its portfolio: a symbol that held a place then (a position of at least one lot, or a
  resting entry order) does not hold one now. The number of places has no field of its own (the CEO's
  allocations write it in many ways, the rest is risk), so the places TAKEN are compared, by symbol and not by
  number: one freed and taken by another symbol counts too. A larger allocation is a feed event, a reason itself;
- the purchase became possible in its portfolio: money came in (a deposit's feed event, or a deposit booked), it is
  `active` again, or a limit of its risk profile, its leverage or its margins changed (`buying_conditions`; a
  limit and the end of a reduce-only have no feed event);
- the price (`last` of the signals answer, the one the PM reads) moved by more than one expected deviation from
  the price of the run that saw it: the standard deviation of the last DEVIATION_DAYS daily returns, from the
  daily bars in the database (`bars_1d`): no provider, model or Sestante call. The ATR was left out: it also
  holds each day's range, so it is wider and would skip more;
- the Rome day is another one (only the same day's runs are read);
- its market closes within the hour (`last_hour`): the PM proposes its entries in the last hour before the close of
  the day, whatever it saw before (its instructions, «Finestra pre-chiusura»). On most days those are the 17:05 and
  21:05 runs, which always start; on a half day (24/12: New York closes at 19:00 Rome, Paris at 14:05) and in the
  weeks when only one side has changed the clocks it is an hourly one.
Anything missing (price, deviation, places, conditions, a row written before these fields) → new."""

import statistics
import uuid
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
from smtrading.giri.vista import execution_of
from smtrading.instruments.market_hours import CALENDARS, local_date, session_on
from smtrading.instruments.models import Instrument

DEVIATION_DAYS = 20
BARS_MAX_AGE = timedelta(days=7)  # the last daily bar: a long weekend, not a symbol no longer followed
LAST_HOUR = timedelta(hours=1)
ACTIVE = "active"
# the limits an entry is checked against (`risk.checks`); the options' ones are not the strategies'
PROFILE_LIMITS = ("max_order_notional_eur", "max_position_pct", "max_daily_loss_pct", "max_daily_loss_eur",
                  "allowed_symbols", "allowed_asset_classes", "allowed_markets")
PORTFOLIO_LIMITS = ("leverage", "maintenance_margin_pct", "warning_margin_pct")
DEPOSIT_CATEGORIES = ("versamento", "non_spiegato")  # of `cash.movement`: not a dividend, not interest
JUMP = Decimal("0.2")  # a daily return beyond it is a split or a seam between providers, or makes σ useless


@dataclass(frozen=True)
class Seen:
    at: str  # HH:MM, Rome
    price: Decimal | None
    occupied: frozenset[str] | None
    fire: datetime
    buying: dict[str, Any] | None  # `buying_conditions` of the portfolio


def price_of(v: Any) -> Decimal | None:
    try:
        d = Decimal(str(v)) if v is not None else None
    except (ArithmeticError, ValueError):
        return None
    return d if d is not None and d.is_finite() and d > 0 else None


def _ts(v: Any) -> datetime | None:
    try:
        d = datetime.fromisoformat(str(v))
    except (TypeError, ValueError):
        return None
    return d if d.tzinfo is not None else None


def seen_in(rows: Iterable[tuple[str, datetime, Any]], executions: list[dict[str, Any]] | None,
            reads: list[tuple[datetime, str | None]]) -> dict[str, Seen]:
    """Signal key -> the latest run that saw it. `rows`: (routine id, fire, controlli) of the day's started runs;
    `executions`: Paperclip's, None when not known (nothing is known to have been seen); `reads`: the PM's reads
    of the signals (`signal_reads`)."""
    out: dict[str, Seen] = {}
    if executions is None:
        return out
    for routine_id, fire, controlli in sorted(rows, key=lambda r: r[1], reverse=True):
        keys = (controlli or {}).get("segnali_ingresso") or []
        if not keys:
            continue
        e = execution_of(routine_id, fire, executions)
        closed = _ts(e.get("closed_at")) if e is not None else None
        if closed is None or str(e.get("status") or "").lower() != "done":
            continue
        read = {pid for at, pid in reads if fire <= at <= closed}
        entries, places = controlli.get("ingressi") or {}, controlli.get("posti_occupati") or {}
        buying = controlli.get("acquisti") or {}
        for key in keys:
            pid = key.split(":", 1)[0]
            if key in out or not read & {None, pid}:
                continue
            taken = places.get(pid)
            out[key] = Seen(fire.astimezone(ZoneInfo(TZ)).strftime("%H:%M"),
                            price_of((entries.get(key) or {}).get("prezzo")),
                            frozenset(taken) if isinstance(taken, list) else None, fire, buying.get(pid))
    return out


def why_new(seen: Seen | None, price: Decimal | None, occupied: Iterable[str] | None,
            deviation: Decimal | None, buying: dict[str, Any] | None, deposit: datetime | None) -> str | None:
    """Why the signal is new (None: already seen). `buying`: its portfolio's conditions now; `deposit`: the last
    money that came in."""
    if seen is None:
        return "mai visto"
    if seen.occupied is None or occupied is None:
        return "dati mancanti"
    if seen.occupied - set(occupied):
        return "posto liberato"
    if seen.buying is None or buying is None:
        return "dati mancanti"
    if deposit is not None and deposit > seen.fire:
        return "versamento"
    if buying.get("stato") == ACTIVE and seen.buying.get("stato") != ACTIVE:
        return "di nuovo attivo"
    if buying.get("limiti") != seen.buying.get("limiti"):
        return "limiti cambiati"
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


async def signal_reads(session: AsyncSession, agent_id: uuid.UUID, start: datetime,
                       end: datetime) -> list[tuple[datetime, str | None]]:
    """(when, portfolio id or None for all) of the agent's get_active_signals that gave the signals, from the
    register of the MCP calls. A call that waited WAIT_S answered «computing», without any. One indexed read
    (ix_mcp_audit_log_method_created / _agent_created), a few dozen rows a day."""
    from smtrading.agents.models import McpAuditLog
    from smtrading.mcp.runtime import OUTCOME_OK
    from smtrading.mcp.tools_signals import WAIT_S

    rows = await session.execute(select(McpAuditLog.created_at, McpAuditLog.params).where(
        McpAuditLog.agent_id == agent_id, McpAuditLog.method == "get_active_signals",
        McpAuditLog.outcome == OUTCOME_OK, McpAuditLog.latency_ms < WAIT_S * 1000,
        McpAuditLog.created_at >= start, McpAuditLog.created_at <= end))
    return [(at, None if params["portfolio_id"] is None else str(params["portfolio_id"]))
            for at, params in rows.all() if "portfolio_id" in (params or {})]


async def buying_conditions(session: AsyncSession, pids: list) -> dict[str, dict[str, Any]]:
    """Portfolio id -> {"stato", "limiti"}: what decides whether an entry is accepted, places and cash apart."""
    from smtrading.portfolios.models import Portfolio
    from smtrading.risk.profiles import effective_risk_profile

    def plain(v: Any) -> Any:
        return sorted(v) if isinstance(v, list) else str(v.normalize()) if isinstance(v, Decimal) else v

    out = {}
    for p in await session.scalars(select(Portfolio).where(Portfolio.id.in_(pids))):
        profile = await effective_risk_profile(session, p)
        limits = {f: plain(getattr(p, f)) for f in PORTFOLIO_LIMITS}
        if profile is not None:
            limits |= {f: plain(getattr(profile, f)) for f in PROFILE_LIMITS}
        out[str(p.id)] = {"stato": str(p.status), "limiti": limits}
    return out


async def last_deposits(session: AsyncSession, pids: list, since: datetime, now: datetime) -> dict[str, datetime]:
    """Portfolio id -> the last money that came in after `since`, up to `now`: its feed events (`cash.movement` on a real
    account, `portfolio.cash` on the others) and the deposits booked in the ledger (a movement already told and
    booked later from the panel has no second event)."""
    from smtrading.activity.models import Activity
    from smtrading.ledger.models import Account, Journal, JournalLine, JournalType

    out: dict[str, datetime] = {}

    def add(pid: Any, at: datetime) -> None:
        out[str(pid)] = max(at, out.get(str(pid), at))

    for pid, at, kind, data in (await session.execute(
            select(Activity.portfolio_id, Activity.ts, Activity.type, Activity.data).where(
                Activity.ts > since, Activity.ts <= now, Activity.portfolio_id.in_(pids),
                Activity.type.in_(("cash.movement", "portfolio.cash"))))).all():
        data = data or {}
        came_in = data.get("category") in DEPOSIT_CATEGORIES and not str(data.get("amount")).startswith("-") \
            if kind == "cash.movement" else data.get("type") == "deposit"
        if came_in:
            add(pid, at)
    for pid, at in (await session.execute(
            select(Account.portfolio_id, Journal.created_at).join(JournalLine, JournalLine.account_id == Account.id)
            .join(Journal, Journal.id == JournalLine.journal_id).where(
                Journal.created_at > since, Journal.created_at <= now, Journal.type == JournalType.DEPOSIT,
                Account.portfolio_id.in_(pids)))).all():
        add(pid, at)
    return out
