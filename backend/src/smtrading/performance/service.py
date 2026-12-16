"""Portfolio performance from the `equity_snapshots` (periodic and day_open rows).

- `series`: snapshots with ts >= now - period, oldest first, equity in cents, downsampled
  for transport: periods of 1m and longer keep only the `day_open` points (all points when
  the period has no day_open yet); every series is then cut into at most `MAX_SERIES_POINTS`
  equal buckets of consecutive points, keeping the last point of each bucket;
- owner 15/12 (revisione 1·G1, Reale USA read +558% with its deposits): the statistics are
  net of the external cash flows (deposits, withdrawals and a reversal of one), the same
  flows as the «Andamento» chart (`performance.flows.portfolio_flows`), each in EUR at
  the reference rate of its own day (`dated`: rilettura 15/12 point 1, the snapshots
  around it were valued at the rate of their time, and today's rate put the difference
  into the 5-minute period of the flow, which the Dietz weight then amplified; the chart
  nets the flows additively and keeps today's rate) through the caller's quote source
  `qs` (`get_fx_rate_on`), time-weighted: between two consecutive
  snapshots a and b with the flows F_i in (a.ts, b.ts], the period return is the
  Modified Dietz one, (b - a - sum F_i) / (a + sum w_i F_i) with w_i the share of the
  period left after the flow (b.ts - F_i.ts) / (b.ts - a.ts) (snapshots every 5 minutes:
  almost always no flow or w close to 1; a period without capital at work is left out);
  then
- `return_pct` = (product of (1 + period returns) - 1) x 100 (without flows: last / first
  - 1); None when the first value is not positive and no period could be chained;
- `max_drawdown_pct`: the deepest fall from a running peak of that chained index,
  (value / peak - 1) x 100, so 0 or negative;
- `sharpe`: mean / sample standard deviation of the day-over-day returns of the
  `day_open` snapshots in the period (net of the flows between them, the same way),
  x sqrt(252); None with fewer than 3 day_open points or a zero deviation.
- Flows that cannot be valued (a currency without a rate of the flow's day, or no `qs`
  and a flow not in EUR): the three statistics are None, never a deposit read as a gain.

The statistics are computed on every snapshot of the period (periodic and day_open), not
on the downsampled series; the series is the equity as it is. Ratios are Decimal
quantized to 4 decimals (None when there is no series).
"""

from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from itertools import pairwise
from typing import Any, Literal, get_args
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.common.money import quantize_money
from smtrading.performance.flows import portfolio_flows
from smtrading.risk.models import EquitySnapshot, SnapshotKind

Period = Literal["1d", "1w", "1m", "3m", "1y", "all"]
PERIODS: tuple[str, ...] = get_args(Period)
SPANS = {
    "1d": timedelta(days=1), "1w": timedelta(weeks=1), "1m": timedelta(days=30),
    "3m": timedelta(days=90), "1y": timedelta(days=365), "all": None,
}
_DAILY_SERIES_PERIODS = frozenset({"1m", "3m", "1y", "all"})
MAX_SERIES_POINTS = 500
_TRADING_DAYS = 252
_PREC = 60
_Q4 = Decimal("0.0001")


def _q4(value: Decimal) -> Decimal:
    return value.quantize(_Q4, rounding=ROUND_HALF_EVEN)


def _return_pct(first: Decimal, last: Decimal) -> Decimal | None:
    if first <= 0:
        return None
    return _q4((last / first - 1) * 100)


def _max_drawdown_pct(values: list[Decimal]) -> Decimal:
    peak: Decimal | None = None
    worst = Decimal(0)
    for v in values:
        if peak is None or v > peak:
            peak = v
        if peak > 0:
            worst = min(worst, (v / peak - 1) * 100)
    return _q4(worst)


def _sharpe(day_opens: list[Decimal]) -> Decimal | None:
    if len(day_opens) < 3 or any(v <= 0 for v in day_opens[:-1]):
        return None
    returns = [b / a - 1 for a, b in pairwise(day_opens)]
    n = len(returns)
    mean = sum(returns, Decimal(0)) / n
    variance = sum(((r - mean) ** 2 for r in returns), Decimal(0)) / (n - 1)
    if variance == 0:
        return None
    return _q4(mean / variance.sqrt() * Decimal(_TRADING_DAYS).sqrt())


def _period_returns(points: list[tuple[datetime, Decimal]],
                    flows: list[dict]) -> list[Decimal | None]:
    """The Modified Dietz return of each pair of consecutive points, net of the flows in
    between (None: no capital at work in the period)."""
    out: list[Decimal | None] = []
    i = 0
    for (a_ts, a), (b_ts, b) in pairwise(points):
        moved = weighted = Decimal(0)
        span = Decimal(str((b_ts - a_ts).total_seconds()))
        while i < len(flows) and flows[i]["ts"] <= b_ts:
            f = flows[i]
            if f["ts"] > a_ts:
                moved += f["eur"]
                left = Decimal(str((b_ts - f["ts"]).total_seconds()))
                weighted += f["eur"] * (left / span if span > 0 else Decimal(1))
            i += 1
        capital = a + weighted
        out.append(None if capital <= 0 or a < 0 else (b - a - moved) / capital)
    return out


def flow_neutral_stats(rows: list, flows: list[dict]
                       ) -> tuple[Decimal | None, Decimal, Decimal | None]:
    """(return_pct, max_drawdown_pct, sharpe) of the snapshot `rows` [(ts, kind, equity)]
    (oldest first) net of the `flows` [{ts, eur}] (oldest first): see the module
    docstring."""
    with localcontext() as ctx:
        ctx.prec = _PREC
        return _flow_neutral_stats(rows, flows)


def _flow_neutral_stats(rows: list, flows: list[dict]
                        ) -> tuple[Decimal | None, Decimal, Decimal | None]:
    flows = sorted(flows, key=lambda f: f["ts"])
    points = [(ts, eq) for ts, _, eq in rows]
    returns = _period_returns(points, flows)
    index = [Decimal(1)]
    for r in returns:
        index.append(index[-1] if r is None else index[-1] * (1 + r))
    chained = any(r is not None for r in returns)
    ret = _q4((index[-1] - 1) * 100) if (points[0][1] > 0 or chained) else None
    day_opens = [(ts, eq) for ts, kind, eq in rows if kind == SnapshotKind.day_open]
    return ret, _max_drawdown_pct(index), _sharpe_of(_period_returns(day_opens, flows))


def _sharpe_of(returns: list[Decimal | None]) -> Decimal | None:
    if len(returns) < 2 or any(r is None for r in returns):
        return None
    n = len(returns)
    mean = sum(returns, Decimal(0)) / n  # type: ignore[arg-type]
    variance = sum(((r - mean) ** 2 for r in returns), Decimal(0)) / (n - 1)  # type: ignore[operator]
    if variance == 0:
        return None
    return _q4(mean / variance.sqrt() * Decimal(_TRADING_DAYS).sqrt())


async def _flows(session: AsyncSession, qs: Any, portfolio_id: UUID,
                 rows: list) -> list[dict] | None:
    """The portfolio's flows after its first snapshot of the window up to its last one
    (None: not all can be valued)."""
    if len(rows) < 2:
        return []
    return (await portfolio_flows(session, qs, {portfolio_id: [(rows[0][0], rows[0][2])]},
                                  rows[-1][0], dated=True)).get(portfolio_id, [])


def downsample[T](points: list[T], limit: int = MAX_SERIES_POINTS) -> list[T]:
    """At most `limit` points: the last of each run of ceil(n / limit) consecutive points."""
    size = -(-len(points) // limit)
    if size <= 1:
        return points
    return [points[min(i + size, len(points)) - 1] for i in range(0, len(points), size)]


async def get_performance(
    session: AsyncSession, portfolio_id: UUID, period: Period, *,
    now: datetime | None = None, qs: Any = None,
) -> dict:
    """Series and statistics of `period` (module docstring); `qs` values the flows not in
    EUR (None: only EUR ones can be)."""
    if period not in SPANS:
        raise SMTError(
            ErrorCode.INVALID_ORDER, f"period must be one of {list(PERIODS)}",
            {"field": "period", "allowed": list(PERIODS)},
        )
    span = SPANS[period]
    stmt = (
        select(EquitySnapshot.ts, EquitySnapshot.kind, EquitySnapshot.equity_eur)
        .where(EquitySnapshot.portfolio_id == portfolio_id)
        .order_by(EquitySnapshot.ts, EquitySnapshot.id)
    )
    if span is not None:
        stmt = stmt.where(EquitySnapshot.ts >= (now or datetime.now(UTC)) - span)
    rows = (await session.execute(stmt)).all()

    if not rows:
        return {"series": [], "return_pct": None, "max_drawdown_pct": None, "sharpe": None}
    points = rows
    if period in _DAILY_SERIES_PERIODS:
        points = [r for r in rows if r[1] == SnapshotKind.day_open] or rows
    series = [
        {"ts": ts, "equity_eur": quantize_money(eq, "EUR")} for ts, _, eq in downsample(points)
    ]
    flows = await _flows(session, qs, portfolio_id, rows)
    if flows is None:
        return {"series": series, "return_pct": None, "max_drawdown_pct": None,
                "sharpe": None}
    with localcontext() as ctx:
        ctx.prec = _PREC
        ret, drawdown, sharpe = flow_neutral_stats(rows, flows)
        return {"series": series, "return_pct": ret, "max_drawdown_pct": drawdown,
                "sharpe": sharpe}


async def return_pcts(
    session: AsyncSession, portfolio_ids: list[UUID], period: Period, *,
    now: datetime | None = None, qs: Any = None,
) -> dict[UUID, Decimal | None]:
    """get_performance's `return_pct` for many portfolios: the first and the last snapshot
    of the window (by ts then id) in two queries, plus the flows of the window in one; a
    portfolio with flows in between is computed by `get_performance` (time-weighted, its
    every snapshot). None without snapshots."""
    if period not in SPANS:
        raise SMTError(
            ErrorCode.INVALID_ORDER, f"period must be one of {list(PERIODS)}",
            {"field": "period", "allowed": list(PERIODS)},
        )
    ids = sorted(set(portfolio_ids), key=str)
    out: dict[UUID, Decimal | None] = dict.fromkeys(ids)
    if not ids:
        return out
    span = SPANS[period]
    base = select(EquitySnapshot.portfolio_id, EquitySnapshot.equity_eur).where(
        EquitySnapshot.portfolio_id.in_(ids))
    if span is not None:
        base = base.where(EquitySnapshot.ts >= (now or datetime.now(UTC)) - span)
    pid = EquitySnapshot.portfolio_id
    first = dict((await session.execute(
        base.ext(distinct_on(pid)).order_by(pid, EquitySnapshot.ts, EquitySnapshot.id))).all())
    last = dict((await session.execute(
        base.ext(distinct_on(pid))
        .order_by(pid, EquitySnapshot.ts.desc(), EquitySnapshot.id.desc())
    )).all())
    starts = dict((await session.execute(
        select(EquitySnapshot.portfolio_id, func.min(EquitySnapshot.ts))
        .where(EquitySnapshot.portfolio_id.in_(list(first)),
               *([EquitySnapshot.ts >= (now or datetime.now(UTC)) - span] if span else []))
        .group_by(EquitySnapshot.portfolio_id))).all()) if first else {}
    ends = dict((await session.execute(
        select(EquitySnapshot.portfolio_id, func.max(EquitySnapshot.ts))
        .where(EquitySnapshot.portfolio_id.in_(list(first)))
        .group_by(EquitySnapshot.portfolio_id))).all()) if first else {}
    flows = await portfolio_flows(
        session, _AnyRate() if qs is None else qs,
        {p: [(ts, Decimal(0))] for p, ts in starts.items()},
        max(ends.values()) if ends else datetime.now(UTC))
    with localcontext() as ctx:
        ctx.prec = _PREC
        for p, value in first.items():
            moved = [f for f in (flows.get(p) or []) if f["ts"] <= ends[p]]
            if moved:
                out[p] = (await get_performance(session, p, period, now=now, qs=qs)
                          )["return_pct"]
            else:
                out[p] = _return_pct(value, last[p])
    return out


class _AnyRate:
    """Only to learn whether a portfolio had flows at all (their amount is not used)."""

    async def get_fx_rate(self, base: str, quote: str) -> Decimal:
        return Decimal(1)
