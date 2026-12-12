"""The worker job «laboratorio prove» (owner 12/12, spec 2026-12-12-lab-portafogli-per-strategia). Every TICK_S:

1. the trials opened and ended from the lifecycle and the criteria (`prove.apri_e_chiudi`);
2. each trial portfolio not archived is run like a twin (`TwinsJob.run_pair`): an open trial with one plan, its
   strategy's universe with the nightly signals (`prove.segnali`: each market's day waits for the night of that
   day, at most `prove.SIGNAL_WAIT` after the close), signal at the close → order for the next open, the
   backtester's sizing, fees and slippage; an ended trial with no plan, so its waiting entries are canceled and its
   positions closed at the next open;
3. the declared stop on the open trials' positions (`prove.proteggi`);
4. the ended trials' portfolios archived once flat (`prove.archivia`);
5. the owner asked for his yes, once, for each strategy the CEO passed to `new_reale` (`consensi.service.chiedi_lab`)."""

import asyncio
import dataclasses
import logging
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.consensi import service as consensi
from smtrading.events import dispatch_post_commit
from smtrading.flow import pulses
from smtrading.lab import prove
from smtrading.lab.criteria import STALE_DAYS, lab_criteria
from smtrading.lab.lifecycle import lab_lifecycle
from smtrading.lab.models import LabProva
from smtrading.lab.runner import ROME
from smtrading.portfolios.models import Portfolio, PortfolioStatus
from smtrading.twins.evaluate import LAB, Plan
from smtrading.twins.job import TwinsJob
from smtrading.worker.jobstate import job_tick

log = logging.getLogger("smtrading.lab")

TICK_S = 300
STALE_AFTER = timedelta(days=STALE_DAYS * 7 // 5)  # STALE_DAYS trading days are at least this many days


class LabProveJob:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], router: Any, redis=None, *,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC), tick_s: float = TICK_S) -> None:
        self._sm, self._router, self._redis, self._clock, self._tick_s = sessionmaker, router, redis, clock, tick_s
        self._twins = TwinsJob(sessionmaker, router, redis, clock=clock, bars_pulse=pulses.LAB_TRIAL_BARS)

    async def run(self) -> None:
        while True:
            info = None
            try:
                info = await self.tick()
            except Exception:
                log.exception("laboratorio prove: pass failed")
            await job_tick(info)
            await asyncio.sleep(self._tick_s)

    async def _commit(self, session: AsyncSession) -> None:
        await session.commit()
        await dispatch_post_commit(session, self._redis)

    async def tick(self) -> dict[str, Any]:
        now = self._clock()
        today = now.astimezone(ROME).date()
        async with self._sm() as s:
            states = await lab_lifecycle(s)
            started = dict((await s.execute(select(LabProva.ref, LabProva.iniziata_at).where(
                LabProva.finita_at.is_(None)))).all())
            open_refs = set(started)
            # the criteria (heavy) only for a trial old enough to be stale (STALE_DAYS trading days)
            old = {r for r, at in started.items() if now - at >= STALE_AFTER}
            crit = await lab_criteria(s, self._router, {r: st for r, st in states.items() if r in old},
                                      today, redis=self._redis) if old else {}
            changes = await prove.apri_e_chiudi(s, now, states, crit)
            await self._commit(s)
        evaluated = 0
        stops: list[tuple[Portfolio, Plan]] = []
        for trial, portfolio, plans in await self._portafogli():
            try:
                evaluated += len(await self._twins.run_pair(
                    portfolio, portfolio, plans, [], now, prepare=self._prepare(trial, portfolio)))
            except Exception:
                log.exception("laboratorio: trial portfolio %s not evaluated", portfolio.name)
            stops += [(portfolio, p) for p in plans if p.stop_pct]
        for portfolio, plan in stops:
            try:
                async with self._sm() as s:
                    await prove.proteggi(s, self._router, portfolio, plan.ref, plan.stop_pct, now)
                    await self._commit(s)
            except Exception:
                log.exception("laboratorio: stops of %s not placed", portfolio.name)
        async with self._sm() as s:
            changes += await prove.archivia(s, now)
            await self._commit(s)
        try:
            async with self._sm() as s:
                changes += [f"{ref}: chiesto il sì di Matteo per i conti reali" for ref in await consensi.chiedi_lab(s, now)]
                await self._commit(s)
        except Exception:
            log.exception("laboratorio: the owner was not asked for the real accounts")
        for line in changes:
            log.info("laboratorio: %s", line)
        return {"prove": len(open_refs), "valutazioni": evaluated, "cambi": len(changes)}

    def _prepare(self, trial: LabProva, portfolio: Portfolio):
        async def prepare(plans: list[Plan], market: str, day: date, closed_at: datetime,
                          now: datetime) -> list[Plan] | None:
            if not plans:
                return plans
            async with self._sm() as s:
                got = await prove.segnali(s, trial.ref, portfolio.id, market, day, closed_at, now,
                                          since=trial.iniziata_at)
            if got is None:
                return None

            async def consumed(session: AsyncSession) -> None:
                await prove.segna_consumati(session, portfolio.id, market, day, got.watermark)

            return [dataclasses.replace(p, stored=tuple(sorted(got.signals.items()))) for p in plans], consumed
        return prepare

    async def _portafogli(self) -> list[tuple[LabProva, Portfolio, list[Plan]]]:
        out = []
        async with self._sm() as s:
            for t in list(await s.scalars(select(LabProva).where(LabProva.archiviata_at.is_(None))
                                          .order_by(LabProva.id))):
                p = await s.get(Portfolio, t.portfolio_id)
                if p is None or p.status == PortfolioStatus.archived:
                    continue
                plans: list[Plan] = []
                if t.finita_at is None:
                    decl = await prove.dichiarazione(s, t.ref)
                    if decl is None:
                        continue  # never «no plan» for an open trial: that would close its positions
                    plans = [Plan(ref=t.ref, name=t.ref, type=LAB, params={}, symbols=tuple(decl.universe),
                                  stop_pct=decl.stop_pct)]
                out.append((t, p, plans))
        return out


__all__ = ["TICK_S", "LabProveJob"]
