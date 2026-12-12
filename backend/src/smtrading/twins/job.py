"""The worker job «twins»: every TICK_S, for each twin (not archived, original not
archived):

1. its buy entries still waiting whose strategy is no longer approved are canceled
   (`evaluate.cancel_stale_entries`);
2. for each market of its strategies' symbols and of what it holds, when that market's
   day is due (`calendar.due_day`: after the close, trading days only) and not done yet
   (`job_runs`), the closed daily bars are read with no transaction open, then the day is
   evaluated and its orders placed in one transaction (`evaluate.evaluate`), committed,
   and the order events dispatched.

A symbol whose bar of the day is not there yet makes the market wait (next pass), up to
`calendar.DATA_WAIT` after the close; then it is left out (named in the log). Errors are
logged per twin and market; the next pass tries again (nothing was claimed)."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.common.errors import SMTError
from smtrading.engine.models import OPEN_STATUSES, Order
from smtrading.events import discard_post_commit, dispatch_post_commit
from smtrading.flow import pulses
from smtrading.instruments.models import Instrument
from smtrading.jobs.runs import job_done
from smtrading.marketdata.indicators_service import fetch_bars
from smtrading.marketdata.types import Bar, Timeframe
from smtrading.positions.models import Position
from smtrading.risk.models import JobRun
from smtrading.signals.service import MIN_FETCH_BARS, approved_strategies
from smtrading.twins.calendar import DATA_WAIT, bar_day, due_day
from smtrading.twins.core import JOB, live_twins, run_key
from smtrading.twins.evaluate import (
    Plan,
    cancel_stale_entries,
    close_stale_positions,
    evaluate,
    need_bars,
    plans_for,
)
from smtrading.worker.jobstate import job_tick

log = logging.getLogger("smtrading.twins")

OnClaim = Callable[[AsyncSession], Awaitable[None]]
Prepare = Callable[[list[Plan], str, date, datetime, datetime],
                   Awaitable[tuple[list[Plan], OnClaim | None] | None]]

TICK_S = 300


async def last_evaluated(session: AsyncSession, twin_id, market: str,
                         before: date) -> date | None:
    """The last day of `market` evaluated for the twin before `before` (job_runs)."""
    keys = await session.scalars(select(JobRun.key).where(
        JobRun.job == JOB, JobRun.key.like(f"{twin_id}:{market}:%")))
    days = [d for k in keys if (d := _key_day(k)) is not None and d < before]
    return max(days, default=None)


def _key_day(key: str) -> date | None:
    try:
        return date.fromisoformat(key.rsplit(":", 1)[1])
    except (IndexError, ValueError):
        return None


class TwinsJob:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], router: Any,
                 redis=None, *, clock: Callable[[], datetime] = lambda: datetime.now(UTC),
                 tick_s: float = TICK_S, bars_pulse: str = pulses.TWIN_BARS,
                 bars_values: tuple[str, ...] = ()) -> None:
        self._sm, self._router, self._redis = sessionmaker, router, redis
        self._clock, self._tick_s = clock, tick_s
        self._bars_pulse = bars_pulse  # the river's Prezzi → <reader> pulse (the lab trials: their own node)
        self._bars_values = bars_values  # its values: () the twins, ("ricerca",) the Ricerca notturna's test portfolios

    async def run(self) -> None:
        while True:
            info = None
            try:
                info = await self.tick()
            except Exception:
                log.exception("twins: pass failed")
            await job_tick(info)  # «Salute del sistema»: last pass
            await asyncio.sleep(self._tick_s)

    async def _commit(self, session: AsyncSession) -> None:
        await session.commit()
        await dispatch_post_commit(session, self._redis)

    async def tick(self) -> dict[str, Any]:
        now = self._clock()
        async with self._sm() as session:
            pairs = await live_twins(session)
            approved = await approved_strategies(session) if pairs else []
        done: list[dict] = []
        for twin, original in pairs:
            plans, notes = plans_for(approved, original.id)
            done += await self.run_pair(twin, original, plans, notes, now)
        return {"twins": len(pairs), "evaluated": len(done)}

    async def run_pair(self, twin, original, plans: list[Plan], notes: list[str],
                       now: datetime, prepare: Prepare | None = None) -> list[dict]:
        """One pass of one portfolio run like a twin: its stale entries canceled, its positions
        no longer among `plans` closed, each due market evaluated (also the Ricerca
        notturna's and the Laboratorio's hidden test portfolios: `original` is then the
        portfolio itself). `prepare(plans, market, day, closed_at, now)`, when given, is
        awaited once a market's day is due and not done: (the plans to evaluate it with,
        the Laboratorio's with the night's signals; a hook awaited in the evaluation's own
        transaction once the day is claimed, e.g. what was consumed), or None to wait for
        the next pass."""
        done: list[dict] = []
        try:
            async with self._sm() as session:
                canceled = await cancel_stale_entries(session, twin, plans)
                closed = await close_stale_positions(session, self._router, twin, plans,
                                                     now)
                await self._commit(session)
            if canceled or closed:
                log.info("twin %s: strategy no longer approved: entries canceled %s, "
                         "positions closed at the next session %s", twin.name, canceled,
                         closed)
        except Exception:
            log.exception("twin %s: stale entries not canceled", twin.name)
        for market, symbols in (await self._markets(twin, plans)).items():
            try:
                out = await self._market(twin, original, market, symbols, plans, notes,
                                         now, prepare)
            except Exception:
                log.exception("twin %s: evaluation of %s failed", twin.name, market)
                continue
            if out is not None:
                done.append(out)
        return done

    async def _markets(self, twin, plans: list[Plan]) -> dict[str, list[str]]:
        """market -> the plans' symbols of that market (held and resting symbols make a
        market relevant too: their exits are decided there)."""
        wanted = {s for p in plans for s in p.symbols}
        async with self._sm() as session:
            held = set(await session.scalars(select(Position.symbol).where(
                Position.portfolio_id == twin.id, Position.qty != 0)))
            resting = set(await session.scalars(select(Order.symbol).where(
                Order.portfolio_id == twin.id, Order.status.in_(OPEN_STATUSES))))
            rows = list(await session.scalars(select(Instrument).where(
                Instrument.symbol.in_(wanted | held | resting)))) if wanted | held | resting \
                else []
        out: dict[str, list[str]] = {}
        for i in rows:
            out.setdefault(i.market, [])
            if i.symbol in wanted:
                out[i.market].append(i.symbol)
        return {m: sorted(s) for m, s in sorted(out.items())}

    async def _bars(self, plans: list[Plan], symbols: list[str],
                    now: datetime) -> dict[str, list[Bar] | None]:
        out: dict[str, list[Bar] | None] = {}
        for sym in symbols:
            need = max((need_bars(p) for p in plans if sym in p.symbols), default=1)
            try:
                out[sym] = await fetch_bars(self._router, sym, Timeframe.d1,
                                            max(MIN_FETCH_BARS, need * 3), now)
            except SMTError as e:
                log.warning("twins: bars of %s not read: %s", sym, e.message)
                out[sym] = None
        read = sum(1 for b in out.values() if b)
        await pulses.add(self._redis, self._bars_pulse, *self._bars_values, ok=read == len(out),
                         n=max(read, 1))  # Prezzi → Gemelli (or → Ricerca notturna, → Prove del Laboratorio)
        return out

    async def _market(self, twin, original, market: str, symbols: list[str],
                      plans: list[Plan], notes: list[str], now: datetime,
                      prepare: Prepare | None = None) -> dict | None:
        due = due_day(market, now)
        if due is None:
            return None
        day, closed_at = due
        async with self._sm() as session:
            if await job_done(session, JOB, run_key(twin.id, market, day)):
                return None
        on_claim: OnClaim | None = None
        if prepare is not None:
            ready = await prepare(plans, market, day, closed_at, now)
            if ready is None:
                return None  # e.g. the night's signals not written yet: the next pass
            plans, on_claim = ready
        bars = await self._bars(plans, symbols, now)
        fresh = {s: b for s, b in bars.items()
                 if b and bar_day(market, b[-1].ts) == day}
        missing = sorted(set(symbols) - set(fresh))
        if missing and now < closed_at + DATA_WAIT:
            return None  # the day's bar is not there yet: the next pass tries again
        extra = [f"{s}: barra del {day:%d/%m} non disponibile, simbolo saltato"
                 for s in missing]
        async with self._sm() as session:
            last = await last_evaluated(session, twin.id, market, day)
        since = {s: sum(1 for b in bs if last < bar_day(market, b.ts) <= day) if last else 1
                 for s, bs in fresh.items()}
        qs = self._router  # the engine makes its own memo per call (I2)
        async with self._sm() as session:
            try:
                own = set(await session.scalars(select(Position.symbol).where(
                    Position.portfolio_id == twin.id, Position.qty != 0)))
                instruments = {i.symbol: i for i in await session.scalars(
                    select(Instrument).where(Instrument.market == market,
                                             Instrument.symbol.in_(own | set(symbols))))}
                twin_row = await session.get(type(twin), twin.id)
                original_row = await session.get(type(original), original.id)
                out = await evaluate(session, qs, twin_row, original_row, market, day,
                                     plans=plans, bars=fresh, instruments=instruments,
                                     now=now, notes=[*notes, *extra], since=since)
                if out is not None and on_claim is not None:
                    await on_claim(session)
                await self._commit(session)
            except BaseException:
                await session.rollback()
                discard_post_commit(session)
                raise
        return out.as_dict() if out is not None else None
