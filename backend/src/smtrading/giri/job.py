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
4. a fire reached more than LATE late (the worker was stopped): for each agent the last one missed,
   if less than RECOVER old and no later fire of the agent is due, is recovered (decided as in 1-3,
   reason `recupero`, tried again while less than RECOVER old); the others → `perso` (revisione
   16/12);
5. a «parte sempre» time of the switch's setting (`giri.settings.DEFAULT_SEMPRE`: RM 09:00, PM
   09:05, 15:35, 17:05, 21:05, 22:15) starts without the control (`orario_fisso`);
6. a started fire whose Paperclip execution (the reader's fresh copy) ended cancelled or blocked
   becomes `fallito`: not a run done, so the next control reads from the run before it and the
   next fire of a day with no run done is the first of the day.

No transaction is open during the control's market reads' wait on Paperclip, nor during a
Paperclip request. Fires that were neither started nor skipped are told by the system sentinel
(«Ciclo mancato», `giri.vista`)."""

import asyncio
import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.agents.models import Agent
from smtrading.giri import controllo, segnali
from smtrading.giri.models import (
    DUBBIO,
    ERRORE,
    FALLITO,
    IN_CORSO,
    PAPERCLIP,
    PARTITO,
    PERSO,
    PRIMO,
    SALTATO,
    SEMPRE,
    STARTED,
    Giro,
)
from smtrading.giri.routines import (
    AGENT_NAMES,
    BY_ID,
    CONTROLLED,
    PORTFOLIO_MANAGER,
    ROUTINE_IDS,
    Controlled,
    day_bounds,
    fires,
    first_of_day,
    local_day,
)
from smtrading.giri.settings import giri_on, giri_sempre, giri_since, solo_segnali_nuovi
from smtrading.giri.vista import execution_failed, execution_of
from smtrading.paperclip.client import PaperclipError
from smtrading.paperclip.config import PaperclipConfig, load_config
from smtrading.paperclip.cycles import load_cycles
from smtrading.paperclip.routine_run import RoutineRunner
from smtrading.worker.jobstate import job_tick

log = logging.getLogger(__name__)

INTERVAL_S = 20
LATE = timedelta(minutes=15)  # a fire older than this is not started any more
LOOKBACK = timedelta(hours=3)  # fires missed while the worker was stopped: recorded as `perso`
RECOVER = timedelta(minutes=90)  # the last fire missed per agent younger than this is recovered
CYCLES_FRESH = timedelta(minutes=15)  # the reader's copy of the executions, as the sentinel's
RECONCILE = timedelta(days=1)  # started fires matched with their Paperclip execution
STALE_IN_CORSO = timedelta(minutes=3)
CONTROL_TIMEOUT_S = 120.0
# a safety cap only: LATE is the limit (15 minutes of passes every 20 s are 45 tries; revisione
# 16/12: 5 tries were 100 s, less than a Paperclip restart)
MAX_ATTEMPTS = 60

RunnerFactory = Callable[[PaperclipConfig, frozenset[str]], RoutineRunner]


def _executions(state: dict[str, Any], now: datetime) -> list[dict[str, Any]] | None:
    """Paperclip's executions from the reader's copy; None when it is old, failed or missing."""
    try:
        read = datetime.fromisoformat(str(state.get("read_at")))
    except (TypeError, ValueError):
        return None
    if state.get("error") or now - read > CYCLES_FRESH:
        return None
    return state.get("executions") or []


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
            sempre = await giri_sempre(s)
            cfg = await load_config(s)
            await self._reconcile(s, now)
            rows = {(g.routine_id, g.fire_at): g for g in await s.scalars(
                select(Giro).where(Giro.fire_at >= now - LOOKBACK, Giro.fire_at <= now))}
            agents = await self._agents(s)
        # the fires before the switch went on were Paperclip's (its trigger still on)
        start = max(now - LOOKBACK, since or now - LOOKBACK)
        pending = sorted(((fire, c) for c in CONTROLLED for fire in fires(c, start, now + timedelta(seconds=1))),
                         key=lambda x: (x[0], x[1].routine_id))
        recover = self._to_recover(pending, rows, now)
        done: list[tuple[str, str]] = []
        for fire, c in pending:
            row = rows.get((c.routine_id, fire))
            if row is None:
                late = now - fire > LATE
                if late and (c.routine_id, fire) not in recover:
                    if await self._claim(c, fire, agents.get(c.role), PERSO):
                        done.append((c.routine_id, PERSO))
                    continue
                if await self._claim(c, fire, agents.get(c.role), IN_CORSO):
                    done.append((c.routine_id, await self._decide_and_start(
                        c, fire, agents.get(c.role), cfg, now, sempre=sempre, recovered=late)))
            elif self._retry(row, now):
                motivi = row.motivi or [controllo.Reason(
                    "dubbio", "decisione interrotta: il giro parte").dto()]
                done.append((c.routine_id, await self._start(c, fire, cfg, row.perche or DUBBIO, motivi)))
        return done

    @staticmethod
    def _to_recover(pending: list[tuple[datetime, Controlled]], rows: dict, now: datetime) -> set:
        """Per agent, the last fire missed (more than LATE, less than RECOVER old, no row), when no
        later fire of the agent is due or already has its row."""
        out = set()
        for role in {c.role for c in CONTROLLED}:
            mine = [(f, c) for f, c in pending if c.role == role]
            missed = [(f, c) for f, c in mine if (c.routine_id, f) not in rows and LATE < now - f <= RECOVER]
            if not missed:
                continue
            fire, c = max(missed, key=lambda x: x[0])
            later = [(f, x) for f, x in mine if f > fire and (now - f <= LATE or (x.routine_id, f) in rows)]
            if not later:
                out.add((c.routine_id, fire))
        return out

    async def _reconcile(self, s: AsyncSession, now: datetime) -> None:
        """The started fires whose Paperclip execution ended cancelled or blocked → `fallito`."""
        executions = _executions(await load_cycles(s), now)
        if executions is None:
            return
        changed = False
        for g in await s.scalars(select(Giro).where(Giro.esito.in_(STARTED), Giro.fire_at >= now - RECONCILE)):
            e = execution_of(g.routine_id, g.fire_at, executions)
            if execution_failed(e):
                g.esito = FALLITO
                g.errore = f"esecuzione Paperclip {e.get('status')} {e.get('identifier') or ''}".strip()[:300]
                changed = True
                log.warning("giri: %s of %s: Paperclip execution %s", g.routine, g.fire_at.isoformat(),
                            e.get("status"))
        if changed:
            await s.commit()

    @staticmethod
    def _retry(row: Giro, now: datetime) -> bool:
        recovered = any(isinstance(m, dict) and m.get("codice") == "recupero" for m in row.motivi or [])
        if now - row.fire_at > (RECOVER if recovered else LATE) or row.tentativi >= MAX_ATTEMPTS:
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

    async def _seen_entries(self, c: Controlled, fire: datetime, now: datetime,
                            agent_id: uuid.UUID) -> dict[str, segnali.Seen] | None:
        """The entry signals the PM saw today before `fire`; None: not its run, or the setting is off."""
        if c.role != PORTFOLIO_MANAGER:
            return None
        same_agent = [x.routine_id for x in CONTROLLED if x.role == c.role]
        start, _ = day_bounds(local_day(fire))
        async with self._sm() as s:
            if not await solo_segnali_nuovi(s):
                return None
            rows = (await s.execute(select(Giro.routine_id, Giro.fire_at, Giro.controlli).where(
                Giro.routine_id.in_(same_agent), Giro.fire_at >= start, Giro.fire_at < fire,
                Giro.esito.in_(STARTED)))).all()
            executions = _executions(await load_cycles(s), now)
            reads = await segnali.signal_reads(s, agent_id, start, now)
        return segnali.seen_in([tuple(r) for r in rows], executions, reads)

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
            seen_entries = await self._seen_entries(c, fire, now, agent_id)
            async with self._sm() as s:
                try:
                    facts = await asyncio.wait_for(controllo.read_facts(
                        s, self._redis, self._router, agent_id, c.role, since=since, seen_news=seen,
                        now=now, tz=self._tz, seen_entries=seen_entries), self._control_timeout_s)
                finally:
                    await s.rollback()  # the control only reads
        except Exception as e:  # noqa: BLE001 - a control that fails starts the run
            log.warning("giri: control of %s failed: %s", c.title, type(e).__name__)
            return controllo.Verdict(True, DUBBIO, [controllo.Reason(
                "dubbio", f"controllo non riuscito ({type(e).__name__}): il giro parte")], {})
        return controllo.decide(c.role, facts)

    async def _decide_and_start(self, c: Controlled, fire: datetime, agent_id: uuid.UUID | None,
                                cfg: PaperclipConfig, now: datetime, *,
                                sempre: dict[str, list[str]] | None = None, recovered: bool = False) -> str:
        hhmm = fire.astimezone(ZoneInfo(c.tz)).strftime("%H:%M")
        if first_of_day(c, fire) or not await self._started_today(c, fire):
            verdict = controllo.Verdict(True, PRIMO, [controllo.Reason(
                "primo_del_giorno", "primo giro del giorno: parte sempre")], {})
        elif hhmm in (sempre or {}).get(c.role, []):
            verdict = controllo.Verdict(True, SEMPRE, [controllo.Reason(
                "orario_fisso", f"giro delle {hhmm}: parte sempre")], {})
        else:
            verdict = await self._verdict(c, fire, agent_id, now)
        motivi = [r.dto() for r in verdict.reasons]
        if recovered:
            motivi.insert(0, controllo.Reason(
                "recupero", f"giro delle {hhmm} recuperato dopo un fermo del lavoro dei giri").dto())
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
