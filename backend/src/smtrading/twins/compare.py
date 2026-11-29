"""Original against twin («agenti contro regole»), from the equity snapshots (EUR) the
portal already uses (no new numbers):

- the same starting point for both: the twin's first snapshot (it is funded with the
  original's value at its creation) and the original's last snapshot at or before that
  moment (else its first one after);
- the value now: the latest snapshot of each;
- the change since that start in percent, and `gap_pp`: the twin's change less the
  original's, in percentage points (> 0: the rules alone did better than the agents);
- as context only, `since_campaign_pct`: the original's change since the campaign's
  first day (its last snapshot before it, Rome time, else its first one from it on).

A twin without strategies to trade says so (`note`): it stays in cash, its line is flat.
Twins never enter the campaign's totals: this is the only place they are shown with
their originals (portal campaign page, TV «Andamento della campagna», weekly report)."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.common.config import get_settings
from smtrading.neurograph.export import day_bounds
from smtrading.portfolios.models import Portfolio, PortfolioStatus
from smtrading.positions.models import Position
from smtrading.risk.models import EquitySnapshot, JobRun
from smtrading.signals.service import approved_strategies
from smtrading.twins.core import JOB
from smtrading.twins.evaluate import plans_for

_PCT = Decimal("0.01")
NO_STRATEGY = "Nessuna strategia approvata da seguire: il gemello resta in liquidità."
NOT_STARTED = "Gemello non ancora creato."


async def start_values(session: AsyncSession, ids: list, start: date,
                       tz: str | None = None) -> dict[Any, Decimal]:
    """portfolio -> its value (EUR) at the start of local day `start`: the last snapshot
    before it, else the first one from it on."""
    if not ids:
        return {}
    begin, _ = day_bounds(start, tz or get_settings().tz)
    before = dict((await session.execute(
        select(EquitySnapshot.portfolio_id, EquitySnapshot.equity_eur)
        .ext(distinct_on(EquitySnapshot.portfolio_id))
        .where(EquitySnapshot.portfolio_id.in_(ids), EquitySnapshot.ts < begin)
        .order_by(EquitySnapshot.portfolio_id, EquitySnapshot.ts.desc(),
                  EquitySnapshot.id.desc()))).all())
    rest = [i for i in ids if i not in before]
    after = dict((await session.execute(
        select(EquitySnapshot.portfolio_id, EquitySnapshot.equity_eur)
        .ext(distinct_on(EquitySnapshot.portfolio_id))
        .where(EquitySnapshot.portfolio_id.in_(rest), EquitySnapshot.ts >= begin)
        .order_by(EquitySnapshot.portfolio_id, EquitySnapshot.ts,
                  EquitySnapshot.id))).all()) if rest else {}
    return {**before, **after}


async def _first_values(session: AsyncSession,
                        ids: list) -> dict[Any, tuple[Decimal, datetime]]:
    if not ids:
        return {}
    return {pid: (eq, ts) for pid, eq, ts in (await session.execute(
        select(EquitySnapshot.portfolio_id, EquitySnapshot.equity_eur, EquitySnapshot.ts)
        .ext(distinct_on(EquitySnapshot.portfolio_id))
        .where(EquitySnapshot.portfolio_id.in_(ids))
        .order_by(EquitySnapshot.portfolio_id, EquitySnapshot.ts,
                  EquitySnapshot.id))).all()}


async def value_at(session: AsyncSession, pid, at: datetime) -> Decimal | None:
    """The portfolio's last snapshot at or before `at`, else its first one after."""
    before = await session.scalar(
        select(EquitySnapshot.equity_eur).where(EquitySnapshot.portfolio_id == pid,
                                                EquitySnapshot.ts <= at)
        .order_by(EquitySnapshot.ts.desc(), EquitySnapshot.id.desc()).limit(1))
    if before is not None:
        return before
    return await session.scalar(
        select(EquitySnapshot.equity_eur).where(EquitySnapshot.portfolio_id == pid,
                                                EquitySnapshot.ts > at)
        .order_by(EquitySnapshot.ts, EquitySnapshot.id).limit(1))


async def latest_values(session: AsyncSession, ids: list,
                        now: datetime) -> dict[Any, tuple[Decimal, datetime]]:
    if not ids:
        return {}
    return {pid: (eq, ts) for pid, eq, ts in (await session.execute(
        select(EquitySnapshot.portfolio_id, EquitySnapshot.equity_eur, EquitySnapshot.ts)
        .ext(distinct_on(EquitySnapshot.portfolio_id))
        .where(EquitySnapshot.portfolio_id.in_(ids), EquitySnapshot.ts <= now)
        .order_by(EquitySnapshot.portfolio_id, EquitySnapshot.ts.desc(),
                  EquitySnapshot.id.desc()))).all()}


def change_pct(start: Decimal | None, value: Decimal | None) -> Decimal | None:
    if start is None or value is None or start <= 0:
        return None
    return ((value / start - 1) * 100).quantize(_PCT)


def _money(v: Decimal | None) -> Decimal | None:
    return v.quantize(_PCT) if v is not None else None


async def twins_of(session: AsyncSession, original_ids: list) -> dict[Any, Portfolio]:
    """original -> its live twin."""
    if not original_ids:
        return {}
    return {t.twin_of_id: t for t in await session.scalars(
        select(Portfolio).where(Portfolio.twin_of_id.in_(original_ids),
                                Portfolio.status != PortfolioStatus.archived))}


async def comparison(session: AsyncSession, originals: list[Portfolio], start: date,
                     now: datetime) -> list[dict[str, Any]]:
    """One row per original (in the given order): {id, name, code, start_eur, value_eur,
    change_pct, as_of, since, since_campaign_pct, twin: {id, name, start_eur, value_eur,
    change_pct, as_of, since, strategies, positions, last_evaluation} | None, gap_pp,
    note}. With a twin, `start_eur` / `change_pct` / `since` of both are from the twin's
    start; without one, from the campaign start (`since` None)."""
    ids = [p.id for p in originals]
    twins = await twins_of(session, ids)
    twin_ids = [t.id for t in twins.values()]
    starts = await start_values(session, ids, start)
    firsts = await _first_values(session, twin_ids)
    latest = await latest_values(session, ids + twin_ids, now)
    approved = await approved_strategies(session) if twins else []
    held = dict((await session.execute(
        select(Position.portfolio_id, func.count()).where(
            Position.portfolio_id.in_(twin_ids), Position.qty != 0)
        .group_by(Position.portfolio_id))).all()) if twin_ids else {}
    out = []
    for p in originals:
        value, as_of = latest.get(p.id, (None, None))
        campaign_pct = change_pct(starts.get(p.id), value)
        row = {"id": str(p.id), "name": p.name, "code": p.code,
               "start_eur": _money(starts.get(p.id)), "value_eur": _money(value),
               "change_pct": campaign_pct, "as_of": as_of, "since": None,
               "since_campaign_pct": campaign_pct,
               "twin": None, "gap_pp": None, "note": NOT_STARTED}
        t = twins.get(p.id)
        if t is not None:
            plans, _ = plans_for(approved, p.id)
            t_value, t_as_of = latest.get(t.id, (None, None))
            t_start, t_since = firsts.get(t.id, (None, None))
            if t_since is not None:  # both from the twin's start
                o_start = await value_at(session, p.id, t_since)
                row.update(start_eur=_money(o_start), since=t_since,
                           change_pct=change_pct(o_start, value))
            last_run = await session.scalar(
                select(func.max(JobRun.ran_at)).where(JobRun.job == JOB,
                                                     JobRun.key.like(f"{t.id}:%")))
            row["twin"] = {
                "id": str(t.id), "name": t.name, "start_eur": _money(t_start),
                "value_eur": _money(t_value), "as_of": t_as_of, "since": t_since,
                "change_pct": change_pct(t_start, t_value),
                "strategies": [{"ref": x.ref, "name": x.name} for x in plans],
                "positions": int(held.get(t.id, 0)), "last_evaluation": last_run,
            }
            row["note"] = None if plans else NO_STRATEGY
            if row["change_pct"] is not None and row["twin"]["change_pct"] is not None:
                row["gap_pp"] = row["twin"]["change_pct"] - row["change_pct"]
        out.append(row)
    return out


def weekly_line(row: dict[str, Any]) -> str:
    """«Portafoglio Alpaca — agenti +1,20% · regole −0,30% (−1,50 punti) dal 30/11»
    (plain text; both from the twin's start)."""
    def pct(v: Decimal | None) -> str:
        if v is None:
            return "n.d."
        sign = "+" if v > 0 else "−" if v < 0 else ""
        return f"{sign}{abs(v):.2f}%".replace(".", ",")
    twin = row.get("twin")
    if twin is None:
        return f"{row['name']} — agenti {pct(row['change_pct'])} · regole: gemello assente"
    line = f"{row['name']} — agenti {pct(row['change_pct'])} · regole {pct(twin['change_pct'])}"
    if row.get("gap_pp") is not None:
        gap = row["gap_pp"]
        sign = "+" if gap > 0 else "−" if gap < 0 else ""
        line += f" ({sign}{abs(gap):.2f} punti)".replace(".", ",")
    if twin.get("since") is not None:
        line += f" dal {twin['since'].astimezone(ZoneInfo(get_settings().tz)):%d/%m}"
    if row.get("note"):
        line += " — senza strategie, in liquidità"
    return line
