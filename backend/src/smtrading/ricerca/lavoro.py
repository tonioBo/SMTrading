"""The worker job «ricerca notturna» (the worker has the market data, the order engine and Telegram; the `ricerca`
container only searches). Every TICK_S:

1. admissions (`prove_vive.ammetti`);
2. each hidden test portfolio is run like a twin (`TwinsJob.run_pair`) on its candidate's plan: the backtester's
   signals on the closed daily bars, the orders for the next open; a candidate no longer in test (`ritirata`,
   `scaduta`) still holding a position or a resting order gets no plan, so its positions are closed;
3. the judgement (`giudizio.giudica`);
4. after RAPPORTO (Rome) the morning report of the night ended this morning, once (`job_runs`), when the night's
   row is no longer `in_corso`."""

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.activity.models import ActivityLevel
from smtrading.engine.models import OPEN_STATUSES, Order
from smtrading.events import dispatch_post_commit
from smtrading.flow import pulses
from smtrading.jobs.runs import run_job_once
from smtrading.portfolios.models import Portfolio, PortfolioStatus
from smtrading.positions.models import Position
from smtrading.ricerca import giudizio, prove_vive, rapporto, soglie
from smtrading.ricerca.models import IN_PROVA, PROPOSTA, RicercaCandidata, RicercaNotte
from smtrading.telegram.outbox import enqueue
from smtrading.telegram.render import split_message
from smtrading.twins.job import TwinsJob
from smtrading.worker.jobstate import job_tick

log = logging.getLogger("smtrading.ricerca")

TICK_S = 300
JOB_RAPPORTO = "ricerca.rapporto"
CATCHUP_NIGHTS = 2  # review 15/12: the nights before last night still reported when they never were
SOURCE = "system:ricerca"
CATEGORY = "ricerca"


def ordini(valutazioni: list[dict]) -> int:
    """The orders the test portfolios' evaluations placed (entries and exits)."""
    return sum(len(v.get("entries") or ()) + len(v.get("exits") or ()) for v in valutazioni)


class RicercaJob:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], router: Any, redis=None, *,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC), tick_s: float = TICK_S) -> None:
        self._sm, self._router, self._redis, self._clock, self._tick_s = sessionmaker, router, redis, clock, tick_s
        self._twins = TwinsJob(sessionmaker, router, redis, clock=clock, bars_values=("ricerca",))

    async def run(self) -> None:
        while True:
            info = None
            try:
                info = await self.tick()
            except Exception:
                log.exception("ricerca: pass failed")
            await job_tick(info)
            await asyncio.sleep(self._tick_s)

    async def _commit(self, session: AsyncSession) -> None:
        await session.commit()
        await dispatch_post_commit(session, self._redis)

    async def tick(self) -> dict[str, Any]:
        now = self._clock()
        async with self._sm() as s:
            admitted = await prove_vive.ammetti(s, now)
            await self._commit(s)
        evaluated = placed = 0
        for portfolio, plans in await self._portafogli():
            try:
                done = await self._twins.run_pair(portfolio, portfolio, plans, [], now)
            except Exception:
                log.exception("ricerca: test portfolio %s not evaluated", portfolio.name)
                continue
            evaluated += len(done)
            placed += ordini(done)
        await pulses.add(self._redis, pulses.RICERCA_ORD, n=placed)  # Ricerca → Motore ordini on the river
        async with self._sm() as s:
            changes = await giudizio.giudica(s, self._router, now.astimezone(soglie.ROMA).date(), now)
            await self._commit(s)
        for line in changes:
            log.info("ricerca: %s", line)
        sent = await self._rapporto(now)
        return {"ammesse": len(admitted), "valutazioni": evaluated, "cambi": len(changes), "rapporto": sent}

    async def _portafogli(self) -> list[tuple[Portfolio, list]]:
        out = []
        async with self._sm() as s:
            rows = list(await s.scalars(select(RicercaCandidata).where(
                RicercaCandidata.portafoglio_id.is_not(None)).order_by(RicercaCandidata.id)))
            for c in rows:
                p = await s.get(Portfolio, c.portafoglio_id)
                if p is None or p.status == PortfolioStatus.archived:
                    continue
                if c.stato in (IN_PROVA, PROPOSTA):
                    try:
                        out.append((p, [prove_vive.piano(c)]))
                    except Exception:
                        log.exception("ricerca: %s has no valid plan", c.ref)
                    continue
                busy = await s.scalar(select(Position.symbol).where(
                    Position.portfolio_id == p.id, Position.qty != 0).limit(1)) or await s.scalar(
                    select(Order.id).where(Order.portfolio_id == p.id, Order.status.in_(OPEN_STATUSES)).limit(1))
                if busy:
                    out.append((p, []))
        return out

    async def _rapporto(self, now: datetime) -> bool:
        """From RAPPORTO, the report of last night, and (review 15/12) of the CATCHUP_NIGHTS before it never
        reported (a worker off that morning), oldest first, each once."""
        local = now.astimezone(soglie.ROMA)
        if local.time() < soglie.RAPPORTO:
            return False
        yesterday = local.date() - timedelta(days=1)
        sent = False
        for back in range(CATCHUP_NIGHTS, -1, -1):
            sent = await self._rapporto_di(yesterday - timedelta(days=back), now, latest=back == 0) or sent
        return sent

    async def _rapporto_di(self, notte: date, now: datetime, *, latest: bool) -> bool:
        async with self._sm() as s:
            row = await s.get(RicercaNotte, notte)
            if row is None:
                return False
            if row.stato == "in_corso":
                if soglie.in_finestra(now) and notte == soglie.notte_di(now):
                    return False  # still running
                # review 15/12: the `ricerca` container stopped in the window and came back after it: the night
                # would stay «in_corso» for ever, without a report
                row.stato = "interrotta"
                row.fine = row.fine or now
                note = (f"la notte non si è chiusa (servizio della ricerca fermo nella finestra?): segnata "
                        f"interrotta il {now.astimezone(soglie.ROMA):%d/%m alle %H:%M}")
                row.avvisi = [*(row.avvisi or []), note]
                log.warning("ricerca notturna %s: left in corso after its window, marked interrotta", notte)
            if not await run_job_once(s, JOB_RAPPORTO, notte.isoformat()):
                await self._commit(s)
                return False
            candidate = list(await s.scalars(select(RicercaCandidata).where(RicercaCandidata.notte == notte)))
            proposte = list(await s.scalars(select(RicercaCandidata).where(
                RicercaCandidata.proposta_at >= now - timedelta(days=1)))) if latest else []
            text = rapporto.testo(row, candidate, row.scartate, proposte)
            for part, entities in split_message(text):
                await enqueue(s, source=SOURCE, category=CATEGORY, level=ActivityLevel.info, text=part, entities=entities)
            await self._commit(s)
        return True
