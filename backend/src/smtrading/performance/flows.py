"""External cash flows (deposits and withdrawals) and the change net of them: one
definition for the «Andamento» chart, the reports (`reports.period`) and the goals
(`goals.progress`).

- `portfolio_flows`: each portfolio's deposits and withdrawals after a given instant up to
  `now`, in EUR at today's rate (a reversal of one counts too).
- `net_change`: owner 11/12, a deposit is never a gain and a withdrawal never a loss:
  flows = Σ of them (+ deposit, − withdrawal), change = end − start − flows, capital at
  work = start + the deposits (withdrawals not taken off: the money was at work until it
  left; a portfolio born in the period never shows a huge percentage), return = change /
  capital."""

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.common.money import quantize_money
from smtrading.ledger.models import Account, AccountKind, Journal, JournalLine, JournalType

Point = tuple[datetime, Decimal]
EUR = "EUR"


def _eur(value: Decimal | None) -> Decimal | None:
    return None if value is None else quantize_money(value, EUR)


def net_change(start: Decimal, end: Decimal,
               flows: list[Decimal]) -> tuple[Decimal, Decimal, Decimal]:
    """(flows, change, capital) of a move from `start` to `end` with the external cash
    `flows` in between (see the module docstring)."""
    net = sum(flows, Decimal(0))
    return net, end - start - net, start + sum((f for f in flows if f > 0), Decimal(0))


class FixedRates:
    """A quote source answering only `get_fx_rate` to EUR from rates read beforehand (a
    caller that must not reach the market data inside a transaction); an unknown currency
    is PROVIDER_UNAVAILABLE, as the router's."""

    def __init__(self, rates: dict[str, Decimal]) -> None:
        self._rates = {k.upper(): v for k, v in rates.items()}

    async def get_fx_rate(self, base: str, quote: str) -> Decimal:
        base, quote = base.upper(), quote.upper()
        if base == quote:
            return Decimal(1)
        if quote == EUR and base in self._rates:
            return self._rates[base]
        raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE, "fx rate unavailable",
                       {"base": base, "quote": quote})


async def flow_currencies(session: AsyncSession) -> set[str]:
    """The currencies other than EUR of the cash accounts (what `portfolio_flows` may
    have to convert)."""
    return {c.upper() for c in await session.scalars(
        select(Account.asset).distinct().where(Account.kind == AccountKind.cash))
        if c and c.upper() != EUR}


async def fixed_rates(sessionmaker: Any, qs: Any) -> FixedRates:
    """The rates to EUR of every cash currency, read now through `qs` (None: none, so
    only EUR flows are valued); a rate that cannot be read is left out."""
    rates: dict[str, Decimal] = {}
    if qs is not None:
        async with sessionmaker() as session:
            currencies = await flow_currencies(session)
        for ccy in sorted(currencies):
            try:
                rates[ccy] = Decimal(await qs.get_fx_rate(ccy, EUR))
            except SMTError:
                pass
    return FixedRates(rates)


async def _rate(qs: Any, ccy: str, day: date | None) -> Decimal | None:
    """`ccy` to EUR: today's rate (`day` None) or the reference rate of `day`
    (`get_fx_rate_on`, the ECB rate as the goals' benchmark reads it); None when it
    cannot be read (no `qs`, a source without dated rates, a provider error)."""
    if ccy == EUR:
        return Decimal(1)
    if qs is None:
        return None
    try:
        if day is None:
            return Decimal(await qs.get_fx_rate(ccy, EUR))
        on = getattr(qs, "get_fx_rate_on", None)
        return None if on is None else Decimal(await on(ccy, EUR, day))
    except SMTError:
        return None


async def portfolio_flows(session: AsyncSession, qs: Any, series: dict[UUID, list[Point]],
                          now: datetime, *, dated: bool = False,
                          ) -> dict[UUID, list[dict[str, Any]] | None]:
    """Each portfolio's deposits and withdrawals after its first point up to `now`
    ([{ts, eur}], one per journal, in EUR at today's rate as `risk.daily_loss.
    net_cash_flows_eur` values them; a reversal of one counts too): what the client takes
    out of the change so a deposit is not a gain. None for a portfolio whose currency has
    no rate (`qs` None: only EUR is valued). Only the first point of each series is read
    (the TV chart passes just that).

    `dated` (rilettura 15/12 point 1, the time-weighted statistics of
    `performance.service`): each flow at the rate of its own UTC day instead of today's,
    as the snapshots around it were valued at the rate of their time; a flow whose day
    has no rate makes the portfolio None, never valued at today's rate."""
    firsts = {pid: pts[0][0] for pid, pts in series.items() if pts}
    if not firsts:
        return {}
    flow_types = (JournalType.DEPOSIT, JournalType.WITHDRAWAL)
    reversed_journal = aliased(Journal)
    rows = (await session.execute(
        select(Account.portfolio_id, Journal.id, Journal.created_at, Account.asset,
               func.sum(JournalLine.quantity))
        .join(JournalLine, JournalLine.account_id == Account.id)
        .join(Journal, Journal.id == JournalLine.journal_id)
        .outerjoin(reversed_journal, reversed_journal.id == Journal.reversed_journal_id)
        .where(Account.portfolio_id.in_(list(firsts)), Account.kind == AccountKind.cash,
               or_(Journal.type.in_(flow_types),
                   and_(Journal.type == JournalType.REVERSAL,
                        reversed_journal.type.in_(flow_types))),
               Journal.created_at > min(firsts.values()), Journal.created_at <= now)
        .group_by(Account.portfolio_id, Journal.id, Journal.created_at, Account.asset)
        .order_by(Journal.created_at, Journal.id))).all()
    out: dict[UUID, list[dict[str, Any]] | None] = {pid: [] for pid in firsts}
    rates: dict[tuple[str, date | None], Decimal | None] = {}
    for pid, _, ts, ccy, qty in rows:
        if ts <= firsts[pid] or out[pid] is None:
            continue
        key = (ccy, ts.astimezone(UTC).date() if dated else None)
        if key not in rates:
            rates[key] = await _rate(qs, ccy, key[1])
        rate = rates[key]
        if rate is None:
            out[pid] = None
            continue
        out[pid].append({"ts": ts, "eur": _eur(Decimal(qty) * rate)})
    return out
