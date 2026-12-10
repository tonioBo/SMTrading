"""The «Andamento» chart: each portfolio's equity over a range, from the `equity_snapshots`
(the worker writes a `periodic` row every 5 minutes and a `day_open` row per local day,
so nothing is valued on read).

- `1d`, `1w`: the intraday points (every snapshot with ts in [now - span, now]);
- `wtd` («Settimana in corso»): the intraday points from the local Monday 00:00 (the
  weekly goal's period start, `start` of the response) to now, each series opening on
  the portfolio's Monday `day_open` when it has one (else its first snapshot of the
  week): the start of `goals.progress.portfolio_periods`, so the «Totale» of the chart
  (Σ last / Σ first − 1) is the weekly total goal's `pct`;
- `1m`, `3m`, `all`: one point per day (the `day_open` rows of the range) closed by the
  portfolio's latest snapshot, so the curve reaches today; a portfolio with no `day_open`
  in the range (just created) gets every snapshot instead.
Every series is capped to `MAX_SERIES_POINTS` (`downsample`, keeping its first point:
the client computes the % from it). `change_pct` is the change
from the first to the last point (None without a positive first value): the dashboard
compares portfolios of different sizes in percent.

For `1w` and `wtd` each portfolio carries «the weekly goal» while it is active
(`goals.service.weekly_goal`, the compatibility of the former setting): from the local
Monday 00:00, base = its Monday open (or its first snapshot of the week, see
`telegram.weekly_goal.portfolio_weeks`), target = base grown by the goal percent.

`goals` (every range): one item per active goal whose current period overlaps the range,
for the shown scope (all portfolios: the total goals and the goals of the listed
portfolios; one portfolio: its goals only): `goal_id, name, horizon, scope, portfolio_id,
kind, benchmark, target_pct, period_start, period_end` (UTC instants of the local
midnights opening and closing the period), `base_eur` (the goal's start equity,
`goals.progress`) and `target_eur` (`goals.progress.kind_target`: for max_loss the floor,
for beat_index the benchmark's change plus the margin; null without data).
`benchmarks` ({symbol: [{ts, pct}]}): for each benchmark of a listed beat_index goal, its
change in EUR from the goal's period start over the range
(`goals.benchmark.benchmark_series`, downsampled), empty without such a goal. One series
per symbol: when listed goals on the same index have different periods, the one whose
period starts latest gives it (the client rebases each series to the range start).
Each goal line also carries `current_eur` and `pct` (the goal's progress now,
`goals.progress`: the same figures as the Goals page) and `elapsed_pct`; a min goal its
`pace`: the expected gain in EUR, [{ts, eur}], at each local midnight of its period up to
now and at now — base × target × elapsed, the linear pace of `goals.progress.status_of`
(elapsed in business days: linear within a business day, flat on the others), so the
client draws «where we should be» and reads the expected gain today off its last point.
`goal` («Obiettivo», the dashboard's default): the period of the focus goal — the first
active total min goal (`visible_goals` order) whose current period contains today,
`focus_goal_id` of the response (every range; null without one) — from its local
midnight to now, one point per day like `1m`, each series opening on the goal's own start
(`portfolio_periods`: the period's first `day_open`, else the earliest snapshot in it), so
the «Totale» change is the goal's progress; without a focus goal it is `1m`. With
`portfolio_id` (the portfolio page) the focus goal is that portfolio's own first active
min goal running today (none: `1m`), so its change over `goal` is that goal's progress.
`real` (each portfolio): true for a portfolio on a real-money link
(`portfolios.mode.real_money_portfolio_ids`, owner 08/12): listed and drawn like the
others, the client shows it apart as «reale» and never sums it in the «Totale».
`in_totals` (each portfolio): false for a portfolio left out of the total
(`portfolios.in_totals`): the client leaves it out of the «Totale» line; the total goals'
`base_eur` and the weekly `goal` leave it out too (`goals.progress.portfolio_periods`).
Admin-only data: never reaches the agents."""

from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, or_, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.common.money import quantize_money
from smtrading.goals.benchmark import benchmark_change, benchmark_series
from smtrading.goals.periods import Period, elapsed_marks, elapsed_pct
from smtrading.goals.progress import (
    current_period,
    goal_change_pct,
    kind_target,
    local_midnight,
    portfolio_periods,
    round_cents,
    visible_goals,
)
from smtrading.ledger.models import Account, AccountKind, Journal, JournalLine, JournalType
from smtrading.performance.service import MAX_SERIES_POINTS, downsample
from smtrading.portfolios.models import (
    Portfolio,
    PortfolioStatus,
    general_portfolio_ids,
    real_money_portfolio_ids,
)
from smtrading.risk.models import EquitySnapshot, SnapshotKind
from smtrading.telegram.weekly_goal import (
    goal_target,
    load_weekly_goal,
    portfolio_weeks,
    week_monday,
)

RANGES: tuple[str, ...] = ("2h", "6h", "12h", "1d", "wtd", "1w", "1m", "3m", "all", "goal")
WTD = "wtd"  # the current week: from the local Monday 00:00, the span is computed
GOAL = "goal"  # the focus goal's period (else 1m)
SPANS: dict[str, timedelta | None] = {
    "2h": timedelta(hours=2), "6h": timedelta(hours=6), "12h": timedelta(hours=12),
    "1d": timedelta(days=1), WTD: None, "1w": timedelta(weeks=1), "1m": timedelta(days=30),
    "3m": timedelta(days=90), "all": None, GOAL: timedelta(days=30),
}
INTRADAY = frozenset({"2h", "6h", "12h", "1d", WTD, "1w"})
WEEKLY_GOAL_RANGES = frozenset({WTD, "1w"})
_Q2 = Decimal("0.01")

Point = tuple[datetime, Decimal]


def _eur(value: Decimal | None) -> Decimal | None:
    return None if value is None else quantize_money(value, "EUR")


async def _portfolios(session: AsyncSession, portfolio_id: UUID | None) -> list[Portfolio]:
    if portfolio_id is not None:
        p = await session.get(Portfolio, portfolio_id)
        if p is None:
            raise SMTError(ErrorCode.NOT_FOUND, "portfolio not found",
                           {"portfolio_id": str(portfolio_id)})
        return [p]
    return list(await session.scalars(
        select(Portfolio).where(Portfolio.status != PortfolioStatus.archived,
                                Portfolio.id.in_(general_portfolio_ids()))
        .order_by(Portfolio.name)))


async def portfolio_flows(session: AsyncSession, qs: Any, series: dict[UUID, list[Point]],
                          now: datetime) -> dict[UUID, list[dict[str, Any]] | None]:
    """Each portfolio's deposits and withdrawals after its first point up to `now`
    ([{ts, eur}], one per journal, in EUR at today's rate as `risk.daily_loss.
    net_cash_flows_eur` values them; a reversal of one counts too): what the client takes
    out of the change so a deposit is not a gain. None for a portfolio whose currency has
    no rate. Only the first point of each series is read (the TV chart passes just that)."""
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
    rates: dict[str, Decimal | None] = {}
    for pid, _, ts, ccy, qty in rows:
        if ts <= firsts[pid] or out[pid] is None:
            continue
        if ccy not in rates:
            try:
                rates[ccy] = Decimal(await qs.get_fx_rate(ccy, "EUR"))
            except SMTError:
                rates[ccy] = None
        if rates[ccy] is None:
            out[pid] = None
            continue
        out[pid].append({"ts": ts, "eur": _eur(Decimal(qty) * rates[ccy])})
    return out


async def _all_rows(session: AsyncSession, ids: list[UUID], start: datetime | None,
                    now: datetime, *, day_open_only: bool = False) -> dict[UUID, list[Point]]:
    stmt = (
        select(EquitySnapshot.portfolio_id, EquitySnapshot.ts, EquitySnapshot.equity_eur)
        .where(EquitySnapshot.portfolio_id.in_(ids), EquitySnapshot.ts <= now)
        .order_by(EquitySnapshot.portfolio_id, EquitySnapshot.ts, EquitySnapshot.id)
    )
    if start is not None:
        stmt = stmt.where(EquitySnapshot.ts >= start)
    if day_open_only:
        stmt = stmt.where(EquitySnapshot.kind == SnapshotKind.day_open)
    out: dict[UUID, list[Point]] = {}
    for pid, ts, equity in (await session.execute(stmt)).all():
        out.setdefault(pid, []).append((ts, equity))
    return out


async def _latest(session: AsyncSession, ids: list[UUID], start: datetime | None,
                  now: datetime) -> dict[UUID, Point]:
    stmt = (
        select(EquitySnapshot.portfolio_id, EquitySnapshot.ts, EquitySnapshot.equity_eur)
        .ext(distinct_on(EquitySnapshot.portfolio_id))
        .where(EquitySnapshot.portfolio_id.in_(ids), EquitySnapshot.ts <= now)
        .order_by(EquitySnapshot.portfolio_id, EquitySnapshot.ts.desc(),
                  EquitySnapshot.id.desc())
    )
    if start is not None:
        stmt = stmt.where(EquitySnapshot.ts >= start)
    return {pid: (ts, eq) for pid, ts, eq in (await session.execute(stmt)).all()}


async def _week_series(session: AsyncSession, ids: list[UUID], start: datetime,
                       now: datetime, monday: date) -> dict[UUID, list[Point]]:
    """The week's points, each series opening on its Monday `day_open` (the goal's start):
    the points ordered before it are left out, a `day_open` stamped before the Monday
    00:00 (never in practice) is put first."""
    out: dict[UUID, list[Point]] = {}
    rows = (await session.execute(
        select(EquitySnapshot.portfolio_id, EquitySnapshot.ts, EquitySnapshot.equity_eur,
               EquitySnapshot.kind, EquitySnapshot.local_date)
        .where(EquitySnapshot.portfolio_id.in_(ids), EquitySnapshot.ts >= start,
               EquitySnapshot.ts <= now)
        .order_by(EquitySnapshot.portfolio_id, EquitySnapshot.ts, EquitySnapshot.id))).all()
    opened: set[UUID] = set()
    for pid, ts, equity, kind, local_date in rows:
        points = out.setdefault(pid, [])
        if kind == SnapshotKind.day_open and local_date == monday and pid not in opened:
            points.clear()
            opened.add(pid)
        points.append((ts, equity))
    early = (await session.execute(
        select(EquitySnapshot.portfolio_id, EquitySnapshot.ts, EquitySnapshot.equity_eur)
        .where(EquitySnapshot.portfolio_id.in_([i for i in ids if i not in opened]),
               EquitySnapshot.kind == SnapshotKind.day_open,
               EquitySnapshot.local_date == monday, EquitySnapshot.ts < start,
               EquitySnapshot.ts <= now))).all() if len(opened) < len(ids) else []
    for pid, ts, equity in early:
        out.setdefault(pid, []).insert(0, (ts, equity))
    return out


async def _series(session: AsyncSession, ids: list[UUID], range_: str,
                  start: datetime | None, now: datetime) -> dict[UUID, list[Point]]:
    if range_ in INTRADAY:
        return await _all_rows(session, ids, start, now)
    daily = await _all_rows(session, ids, start, now, day_open_only=True)
    latest = await _latest(session, ids, start, now)
    fallback = [pid for pid in ids if pid in latest and pid not in daily]
    if fallback:
        daily.update(await _all_rows(session, fallback, start, now))
    for pid, points in daily.items():
        last = latest.get(pid)
        if last is not None and last[0] > points[-1][0]:
            points.append(last)
    return daily


async def _period_series(session: AsyncSession, ids: list[UUID], start: datetime,
                         now: datetime, first_day: date) -> dict[UUID, list[Point]]:
    """The daily points of a goal's period (see `goal` in the module docstring): each
    series opens on the `day_open` of `first_day`, else on its earliest snapshot from
    `start` (the start of `portfolio_periods`), then one `day_open` per day, closed by
    the latest snapshot."""
    rows = (await session.execute(
        select(EquitySnapshot.portfolio_id, EquitySnapshot.ts, EquitySnapshot.equity_eur,
               EquitySnapshot.local_date)
        .where(EquitySnapshot.portfolio_id.in_(ids), EquitySnapshot.ts >= start,
               EquitySnapshot.ts <= now, EquitySnapshot.kind == SnapshotKind.day_open)
        .order_by(EquitySnapshot.portfolio_id, EquitySnapshot.ts, EquitySnapshot.id))).all()
    daily: dict[UUID, list[Point]] = {}
    opened: set[UUID] = set()
    for pid, ts, equity, local_date in rows:
        if local_date == first_day:
            opened.add(pid)
        daily.setdefault(pid, []).append((ts, equity))
    earliest = {pid: (ts, eq) for pid, ts, eq in (await session.execute(
        select(EquitySnapshot.portfolio_id, EquitySnapshot.ts, EquitySnapshot.equity_eur)
        .ext(distinct_on(EquitySnapshot.portfolio_id))
        .where(EquitySnapshot.portfolio_id.in_(ids), EquitySnapshot.ts >= start,
               EquitySnapshot.ts <= now)
        .order_by(EquitySnapshot.portfolio_id, EquitySnapshot.ts,
                  EquitySnapshot.id))).all()}
    latest = await _latest(session, ids, start, now)
    out: dict[UUID, list[Point]] = {}
    for pid, first in earliest.items():
        points = daily.get(pid, [])
        if pid not in opened:
            points = [first, *(p for p in points if p[0] > first[0])]
        last = latest.get(pid)
        if last is not None and last[0] > points[-1][0]:
            points.append(last)
        out[pid] = points
    return out


async def focus_goal(session: AsyncSession, now: datetime, zone: ZoneInfo,
                     portfolio_id: UUID | None = None) -> tuple[Any, Period] | None:
    """The focus goal of the dashboard (see `goal` in the module docstring) and its
    current period, or None; of a portfolio page (`portfolio_id`): that portfolio's own
    first active min goal running today (a total goal is never its focus)."""
    today = now.astimezone(zone).date()
    for goal, _ in await visible_goals(session):
        if goal.kind != "min":
            continue
        if portfolio_id is None and goal.scope != "total":
            continue
        if portfolio_id is not None and (goal.scope != "portfolio"
                                         or goal.portfolio_id != portfolio_id):
            continue
        period = current_period(goal, today)
        if period.start <= today <= period.end:
            return goal, period
    return None


def goal_pace(period: Period, base: Decimal, target_pct: Decimal, now: datetime,
          zone: ZoneInfo) -> list[dict[str, Any]]:
    """The expected gain in EUR over `period` up to `now` (see the module docstring)."""
    local = now.astimezone(zone)
    rate = base * target_pct / 100 / 100
    out = [{"ts": local_midnight(day, zone), "eur": _eur(rate * pct)}
           for day, pct in elapsed_marks(period, local.date())]
    out = [p for p in out if p["ts"] <= now]
    if local.date() <= period.end and (not out or out[-1]["ts"] < now):
        out.append({"ts": now, "eur": _eur(rate * elapsed_pct(period, local))})
    return out


async def _goals(session: AsyncSession, now: datetime,
                 zone: ZoneInfo) -> tuple[Decimal | None, dict[UUID, dict[str, Any]]]:
    goal = await load_weekly_goal(session)
    if not goal.on:
        return None, {}
    week_start = local_midnight(week_monday(now, zone), zone)
    return goal.pct, {
        w.portfolio_id: {
            "week_start": week_start, "base_eur": _eur(w.start),
            "target_eur": _eur(goal_target(goal.pct, w.start)),
        }
        for w in await portfolio_weeks(session, now, zone)
    }


async def _goal_lines(session: AsyncSession, portfolios: list[Portfolio], single: bool,
                      start: datetime | None, now: datetime,
                      zone: ZoneInfo) -> tuple[list[dict[str, Any]], dict[str, list]]:
    today = now.astimezone(zone).date()
    ids = {p.id for p in portfolios}
    out = []
    bench_periods: dict[str, object] = {}  # symbol -> the latest-starting period
    for goal, _ in await visible_goals(session):
        if (goal.scope == "total" and single) or (
                goal.scope == "portfolio" and goal.portfolio_id not in ids):
            continue
        period = current_period(goal, today)
        opens = local_midnight(period.start, zone)
        closes = local_midnight(period.end + timedelta(days=1), zone)
        if opens > now or (start is not None and closes < start):
            continue
        parts = await portfolio_periods(
            session, period, now, zone, None if goal.scope == "total" else [goal.portfolio_id])
        base = sum((w.start for w in parts), Decimal(0)) if parts else None
        current = sum((w.current for w in parts), Decimal(0)) if parts else None
        bench = None
        if goal.kind == "beat_index" and goal.benchmark:
            bench = await benchmark_change(session, goal.benchmark, period, now, zone)
            known = bench_periods.get(goal.benchmark)
            if known is None or period.start > known.start:
                bench_periods[goal.benchmark] = period
        target = None if base is None else kind_target(goal.kind, goal.target_pct, base, bench)
        out.append({
            "goal_id": goal.id, "name": goal.name, "horizon": goal.horizon,
            "scope": goal.scope, "portfolio_id": goal.portfolio_id, "kind": goal.kind,
            "benchmark": goal.benchmark, "target_pct": goal.target_pct,
            "period_start": opens, "period_end": closes, "base_eur": _eur(base),
            "target_eur": _eur(target), "current_eur": _eur(current),
            "pct": (None if base is None else round_cents(goal_change_pct(base, current))),
            "elapsed_pct": elapsed_pct(period, now.astimezone(zone)),
            "pace": (goal_pace(period, base, goal.target_pct, now, zone)
                     if goal.kind == "min" and base is not None else []),
        })
    benchmarks: dict[str, list] = {}
    for symbol, period in sorted(bench_periods.items()):
        series = await benchmark_series(session, symbol, period, start, now, zone)
        benchmarks[symbol] = [{"ts": ts, "pct": pct.quantize(_Q2, rounding=ROUND_HALF_EVEN)}
                              for ts, pct in downsample(series)]
    return out, benchmarks


def _thin(points: list[Point]) -> list[Point]:
    """`downsample` keeping the first point too (the base of the client's %)."""
    if len(points) <= MAX_SERIES_POINTS:
        return points
    return [points[0], *downsample(points[1:], MAX_SERIES_POINTS - 1)]


def _item(p: Portfolio, points: list[Point], goal: dict[str, Any] | None,
          real: bool = False, flows: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    first = points[0][1] if points else None
    last = points[-1][1] if points else None
    change_pct = None
    if first is not None and first > 0:
        change_pct = ((last / first - 1) * 100).quantize(_Q2, rounding=ROUND_HALF_EVEN)
    return {
        "id": p.id, "name": p.name, "in_totals": p.in_totals, "real": real,
        "series": [{"ts": ts, "equity_eur": _eur(eq)} for ts, eq in _thin(points)],
        "first_eur": _eur(first), "last_eur": _eur(last),
        "change_eur": None if first is None else _eur(last - first),
        "change_pct": change_pct,
        "goal": goal,
        "flows": flows,
        # only the flows the last point already holds: a deposit booked after it (before
        # the next snapshot) is not in `change_eur` yet and would read as a loss
        "flows_eur": (None if flows is None
                      else _eur(sum((f["eur"] for f in flows
                                     if not points or f["ts"] <= points[-1][0]), Decimal(0)))),
    }


async def equity_history(session: AsyncSession, range_: str, *, now: datetime,
                         zone: ZoneInfo, portfolio_id: UUID | None = None,
                         qs: Any = None) -> dict[str, Any]:
    if range_ not in SPANS:
        raise SMTError(
            ErrorCode.INVALID_ORDER, f"range must be one of {list(RANGES)}",
            {"field": "range", "allowed": list(RANGES)},
        )
    span = SPANS[range_]
    start = None if span is None else now - span
    monday = week_monday(now, zone)
    if range_ == WTD:
        start = local_midnight(monday, zone)
    focus = await focus_goal(session, now, zone, portfolio_id)
    if range_ == GOAL and focus is not None:
        start = local_midnight(focus[1].start, zone)
    portfolios = await _portfolios(session, portfolio_id)
    ids = [p.id for p in portfolios]
    if not ids:
        series: dict[UUID, list[Point]] = {}
    elif range_ == GOAL and focus is not None:
        series = await _period_series(session, ids, start, now, focus[1].start)
    elif range_ == GOAL:
        series = await _series(session, ids, "1m", start, now)
    elif range_ == WTD:
        series = await _week_series(session, ids, start, now, monday)
    else:
        series = await _series(session, ids, range_, start, now)
    goal_pct, goals = ((await _goals(session, now, zone)) if range_ in WEEKLY_GOAL_RANGES
                       else (None, {}))
    lines, benchmarks = await _goal_lines(session, portfolios, portfolio_id is not None,
                                          start, now, zone)
    real = set(await session.scalars(
        real_money_portfolio_ids().where(Portfolio.id.in_(ids)))) if ids else set()
    flows = await portfolio_flows(session, qs, series, now) if qs is not None else {}
    return {
        "range": range_, "start": start, "end": now, "goal_pct": goal_pct,
        "portfolios": [_item(p, series.get(p.id, []), goals.get(p.id), p.id in real,
                             flows.get(p.id))
                       for p in portfolios],
        "goals": lines, "benchmarks": benchmarks,
        "focus_goal_id": None if focus is None else focus[0].id,
    }
