"""The worker's «giri» job (E19): with the switch on (`giri.settings`), at each scheduled fire of a
controlled routine (`giri.routines`) it decides whether the run starts and, if so, asks Paperclip
to start it (`paperclip.routine_run`, the only routines it may start).

Each fire gets one `giri` row (unique per routine and fire), claimed before anything else, so a
restart or a second worker never decides twice:

1. the first fire of the agent's local day starts without the control (owner 16/12), and so does
   the next one while the agent has not started yet that day (the first was `perso` or ended
   `errore`: the day's first run is never left to the control, revisione 16/12);
2. otherwise the control (`giri.controllo`) reads the facts as that agent and decides; a control
   that fails or runs past CONTROL_TIMEOUT_S starts the run («dubbio»);
3. a run to start: GET the routine first: its schedule trigger still on in Paperclip → `paperclip`
   (Paperclip starts it, never a double run); else POST run with the idempotency key
   `smtrading-giro:<routine>:<fire>` → `partito`, or `errore` on failure. `errore` and a stale
   `in_corso` (a crash in between) are tried again, same key, while the fire is less than LATE
   old (at every pass: a Paperclip restart of a few minutes does not lose the run); a GET that
   fails does not stop the run (fail-open: Paperclip coalesces a duplicate into the execution
   still open);
4. a fire reached more than LATE late (the worker was stopped) → `perso`, nothing started.

No transaction is open during the control's market reads' wait on Paperclip, nor during a
Paperclip request. Fires that were neither started nor skipped are told by the system sentinel
(«Ciclo mancato», `giri.vista`)."""

import asyncio
import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.agents.models import Agent
from smtrading.giri import controllo
from smtrading.giri.models import (
    DUBBIO,
    ERRORE,
    IN_CORSO,
    PAPERCLIP,
    PARTITO,
    PERSO,
    PRIMO,
    SALTATO,
    STARTED,
    Giro,
)
from smtrading.giri.routines import (
    AGENT_NAMES,
    BY_ID,
    CONTROLLED,
    ROUTINE_IDS,
    Controlled,
    day_bounds,
    fires,
    first_of_day,
    local_day,
)
from smtrading.giri.settings import giri_on, giri_since
from smtrading.paperclip.client import PaperclipError
from smtrading.paperclip.config import PaperclipConfig, load_config
from smtrading.paperclip.routine_run import RoutineRunner
from smtrading.worker.jobstate import job_tick

log = logging.getLogger(__name__)

INTERVAL_S = 20
LATE = timedelta(minutes=15)  # a fire older than this is not started any more
LOOKBACK = timedelta(hours=3)  # fires missed while the worker was stopped: recorded as `perso`
STALE_IN_CORSO = timedelta(minutes=3)
CONTROL_TIMEOUT_S = 120.0
# a safety cap only: LATE is the limit (15 minutes of passes every 20 s are 45 tries; revisione
# 16/12: 5 tries were 100 s, less than a Paperclip restart)
MAX_ATTEMPTS = 60

RunnerFactory = Callable[[PaperclipConfig, frozenset[str]], RoutineRunner]


def idempotency_key(routine_id: str, fire: datetime) -> str:
    return f"smtrading-giro:{routine_id}:{fire.astimezone(UTC).isoformat()}"


class GiriJob:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], redis, router, *,
                 runner_factory: RunnerFactory | None = None,
                 clock: Callable[[], datetime] | None = None, interval_s: float = INTERVAL_S,
                 control_timeout_s: float = CONTROL_TIMEOUT_S, tz: str = "Europe/Rome") -> None:
        self._sm, self._redis, self._router = sessionmaker, redis, router
        self._runner_factory = runner_factory or (lambda cfg, allowed: RoutineRunner(cfg, allowed))
        self._clock = clock or (lambda: datetime.now(UTC))
        self._interval_s, self._control_timeout_s, self._tz = interval_s, control_timeout_s, tz

    async def run(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:
                log.exception("giri: pass failed")
            await job_tick()
            await asyncio.sleep(self._interval_s)

    async def tick(self) -> list[tuple[str, str]]:
        """One pass; [(routine_id, esito)] of the fires handled (for the tests)."""
        now = self._clock()
        async with self._sm() as s:
            if not await giri_on(s):
                return []
            since = await giri_since(s)
            cfg = await load_config(s)
            rows = {(g.routine_id, g.fire_at): g for g in await s.scalars(
                select(Giro).where(Giro.fire_at >= now - LOOKBACK, Giro.fire_at <= now))}
            agents = await self._agents(s)
        done: list[tuple[str, str]] = []
        for c in CONTROLLED:
            # the fires before the switch went on were Paperclip's (its trigger still on)
            for fire in fires(c, max(now - LOOKBACK, since or now - LOOKBACK), now + timedelta(seconds=1)):
                row = rows.get((c.routine_id, fire))
                if row is None:
                    if now - fire > LATE:
                        if await self._claim(c, fire, agents.get(c.role), PERSO):
                            done.append((c.routine_id, PERSO))
                        continue
                    if await self._claim(c, fire, agents.get(c.role), IN_CORSO):
                        done.append((c.routine_id, await self._decide_and_start(c, fire, agents.get(c.role),
                                                                                cfg, now)))
                elif self._retry(row, now):
                    motivi = row.motivi or [controllo.Reason(
                        "dubbio", "decisione interrotta: il giro parte").dto()]
                    done.append((c.routine_id, await self._start(c, fire, cfg, row.perche or DUBBIO, motivi)))
        return done

    @staticmethod
    def _retry(row: Giro, now: datetime) -> bool:
        if now - row.fire_at > LATE or row.tentativi >= MAX_ATTEMPTS:
            return False
        if row.esito == ERRORE:
            return True
        # a crash between the claim and the request: started (the decision, if any, was lost)
        return row.esito == IN_CORSO and now - row.deciso_at > STALE_IN_CORSO

    @staticmethod
    async def _agents(s: AsyncSession) -> dict[str, uuid.UUID]:
        out = {}
        for role, name in AGENT_NAMES.items():
            agent_id = await s.scalar(select(Agent.id).where(Agent.name == name, Agent.active.is_(True)))
            if agent_id is not None:
                out[role] = agent_id
        return out

    async def _claim(self, c: Controlled, fire: datetime, agent_id: uuid.UUID | None, esito: str) -> bool:
        async with self._sm() as s:
            claimed = await s.scalar(insert(Giro).values(
                routine_id=c.routine_id, routine=c.title, agente=AGENT_NAMES[c.role], agent_id=agent_id,
                fire_at=fire, esito=esito, motivi=[], controlli={},
            ).on_conflict_do_nothing(constraint="uq_giri_routine_fire").returning(Giro.id))
            await s.commit()
        if esito == PERSO and claimed is not None:
            log.warning("giri: %s of %s reached too late, not started", c.title, fire.isoformat())
        return claimed is not None

    async def _previous(self, c: Controlled, fire: datetime) -> tuple[datetime | None, set[str]]:
        """(fire of the agent's last started run before `fire`, the news seen at it)."""
        same_agent = [x.routine_id for x in CONTROLLED if x.role == c.role]
        async with self._sm() as s:
            last = await s.scalar(
                select(Giro).where(Giro.routine_id.in_(same_agent), Giro.fire_at < fire,
                                   Giro.esito.in_(STARTED))
                .order_by(Giro.fire_at.desc()).limit(1))
        if last is None:
            return None, set()
        return last.fire_at, set((last.controlli or {}).get("notizie") or [])

    async def _started_today(self, c: Controlled, fire: datetime) -> bool:
        """Whether a run of the agent started earlier in `fire`'s local day."""
        same_agent = [x.routine_id for x in CONTROLLED if x.role == c.role]
        start, _ = day_bounds(local_day(fire))
        async with self._sm() as s:
            return await s.scalar(
                select(Giro.id).where(Giro.routine_id.in_(same_agent), Giro.fire_at >= start,
                                      Giro.fire_at < fire, Giro.esito.in_(STARTED)).limit(1)) is not None

    async def _verdict(self, c: Controlled, fire: datetime, agent_id: uuid.UUID | None,
                       now: datetime) -> controllo.Verdict:
        if agent_id is None:
            return controllo.Verdict(True, DUBBIO, [controllo.Reason(
                "dubbio", f"agente «{AGENT_NAMES[c.role]}» non trovato in SMTrading: il giro parte")], {})
        since, seen = await self._previous(c, fire)
        try:
            async with self._sm() as s:
                try:
                    facts = await asyncio.wait_for(controllo.read_facts(
                        s, self._redis, self._router, agent_id, c.role, since=since, seen_news=seen,
                        now=now, tz=self._tz), self._control_timeout_s)
                finally:
                    await s.rollback()  # the control only reads
        except Exception as e:  # noqa: BLE001 - a control that fails starts the run
            log.warning("giri: control of %s failed: %s", c.title, type(e).__name__)
            return controllo.Verdict(True, DUBBIO, [controllo.Reason(
                "dubbio", f"controllo non riuscito ({type(e).__name__}): il giro parte")], {})
        return controllo.decide(c.role, facts)

    async def _decide_and_start(self, c: Controlled, fire: datetime, agent_id: uuid.UUID | None,
                                cfg: PaperclipConfig, now: datetime) -> str:
        if first_of_day(c, fire) or not await self._started_today(c, fire):
            verdict = controllo.Verdict(True, PRIMO, [controllo.Reason(
                "primo_del_giorno", "primo giro del giorno: parte sempre")], {})
        else:
            verdict = await self._verdict(c, fire, agent_id, now)
        motivi = [r.dto() for r in verdict.reasons]
        async with self._sm() as s:
            await s.execute(update(Giro).where(Giro.routine_id == c.routine_id, Giro.fire_at == fire).values(
                esito=IN_CORSO if verdict.go else SALTATO, perche=verdict.perche, motivi=motivi,
                controlli=verdict.controlli, deciso_at=self._clock()))
            await s.commit()
        if not verdict.go:
            log.info("giri: %s of %s skipped", c.title, fire.isoformat())
            return SALTATO
        return await self._start(c, fire, cfg, verdict.perche, motivi)

    async def _start(self, c: Controlled, fire: datetime, cfg: PaperclipConfig, perche: str | None,
                     motivi: list[dict[str, Any]]) -> str:
        assert c.routine_id in ROUTINE_IDS and BY_ID[c.routine_id] is c
        values: dict[str, Any]
        try:
            if not (cfg.enabled and cfg.complete and not cfg.unreadable):
                raise PaperclipError("Paperclip non configurato o spento in SMTrading")
            async with self._runner_factory(cfg, ROUTINE_IDS) as runner:
                try:
                    paperclip_on = await runner.schedule_on(c.routine_id)
                except PaperclipError as e:  # fail-open: start it (a duplicate is coalesced)
                    log.warning("giri: routine %s unreadable (%s): starting it", c.title, e.message)
                    paperclip_on = False
                if paperclip_on:
                    values = {"esito": PAPERCLIP, "errore": None}
                else:
                    payload = {"smtrading_giro": {
                        "orario": fire.astimezone(UTC).isoformat(), "perche": perche,
                        "motivi": [m.get("testo") for m in motivi][:10]}}
                    run_id = await runner.run(c.routine_id, idempotency_key(c.routine_id, fire), payload)
                    values = {"esito": PARTITO, "run_id": run_id, "errore": None}
        except PaperclipError as e:
            values = {"esito": ERRORE, "errore": e.message[:300]}
        except Exception as e:
            log.exception("giri: start of %s failed", c.title)
            values = {"esito": ERRORE, "errore": type(e).__name__}
        async with self._sm() as s:
            await s.execute(update(Giro).where(Giro.routine_id == c.routine_id, Giro.fire_at == fire).values(
                **values, perche=perche, motivi=motivi, tentativi=Giro.tentativi + 1,
                deciso_at=self._clock()))
            await s.commit()
        level = logging.INFO if values["esito"] != ERRORE else logging.WARNING
        log.log(level, "giri: %s of %s: %s %s", c.title, fire.isoformat(), values["esito"],
                values.get("errore") or "")
        return values["esito"]
