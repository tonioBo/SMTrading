"""The nightly signals of the lab strategies (worker job «lab nightly», spec §13).

Every evening from RUN_AT (22:40 Europe/Rome), once per day (`job_runs` key: the ISO date),
every active lab strategy (`lab.lifecycle`: sperimentale / new / new_reale, a 6th sperimentale
over the cap left out) gets one cage run «full» on its declared data from about NIGHT_DAYS
before today (plus its warm-up) to today. Only the signal of the last bar day of each symbol
is stored (`lab_signals`); `lab_nights` says how the night went per strategy:

- ``ok``: signals stored;
- ``errore``: the data could not be built, the code failed or returned bad signals (the
  message says which); no signals that day;
- ``gabbia_ferma``: the cage is down: its heartbeat (``.heartbeat`` in the job root,
  touched at least every 10 s also while a run executes) is older than HEARTBEAT_MAX_S, or
  it did not finish the job within its wait once it took it (STARTED). A busy cage (a long
  development job) is alive: tonight's jobs are marked NIGHT and go first, and are waited for.
  Once the cage is down every remaining strategy is ``gabbia_ferma`` without waiting.

Monday to Friday; on Saturday and Sunday only the strategies with a crypto symbol in their
universe. A restart the same evening resumes: a strategy with its night already written is
not run again. When every strategy is done the day is claimed, and in the same transaction
the messages go to Telegram (`source="system:lab"`): one for the cage down, one listing the
code errors, one per strategy at its second non-ok night in a row («2 giorni di borsa»: the
nights are written only on the days it runs), which is also an activity for the CEO
(`lab.no_signals`, warning, global: every agent reads it) to decide whether to close its
positions. Open positions keep their protections; nothing is closed here.

Each pass also publishes the cage's queue (job folders with READY and no DONE) in Redis
(QUEUE_KEY) for «Salute del sistema»: the api has no access to the job folder."""

import asyncio
import json
import logging
import uuid
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime, time, timedelta
from time import monotonic

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.activity.mapping import ActivityDraft
from smtrading.activity.models import ActivityLevel
from smtrading.activity.service import record_activity
from smtrading.common.errors import SMTError
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.jobs.runs import job_done, run_job_once
from smtrading.lab import jobs
from smtrading.lab.data import build_job_data
from smtrading.lab.declaration import parse_declaration, parse_signals
from smtrading.lab.lifecycle import lab_lifecycle
from smtrading.lab.models import LabNight, LabSignal, LabStrategy
from smtrading.lab.runner import CAGE_WAIT_S, ROME, data_start, read_job_bars
from smtrading.risk.models import JobRun
from smtrading.telegram.outbox import enqueue
from smtrading.telegram.render import split_message
from smtrading.worker.jobstate import job_tick

log = logging.getLogger(__name__)

JOB = "lab.nightly"
RUN_AT = time(22, 40)
TICK_S = 300
NIGHT_DAYS = 400
HEARTBEAT_MAX_S = 120.0
SOURCE = "system:lab"
CATEGORY = "system"
QUEUE_KEY = "lab:cage"
QUEUE_TTL_S = 3600
NIGHT_OK, ERROR, GABBIA = "ok", "errore", "gabbia_ferma"
BAD_NIGHTS = 2
MAX_LINE = 300


def _utcnow() -> datetime:
    return datetime.now(UTC)


def night_day(now: datetime) -> date:
    return now.astimezone(ROME).date()


def due(now: datetime) -> bool:
    return now.astimezone(ROME).time() >= RUN_AT


def runs_on(day: date, *, has_crypto: bool) -> bool:
    return day.weekday() < 5 or has_crypto


def last_due_night(today: date, *, has_crypto: bool) -> date:
    """The newest night that must exist by ``today`` (the last run day before it: tonight's
    may still be running)."""
    d = today - timedelta(days=1)
    while not runs_on(d, has_crypto=has_crypto):
        d -= timedelta(days=1)
    return d


async def crypto_symbols(session, symbols: Iterable[str]) -> set[str]:
    """Which of ``symbols`` (upper case) are crypto in the catalog."""
    wanted = {str(s).upper() for s in symbols}
    if not wanted:
        return set()
    return set(await session.scalars(
        select(Instrument.symbol).where(Instrument.symbol.in_(wanted),
                                        Instrument.asset_class == AssetClass.crypto)))


def bad_streak(statuses: Iterable[str]) -> int:
    """Non-ok nights in a row from the newest (``statuses`` newest first)."""
    n = 0
    for s in statuses:
        if s == NIGHT_OK:
            break
        n += 1
    return n


def _strategie(n: int) -> str:
    return f"{n} strategia" if n == 1 else f"{n} strategie"


def cage_down_text(refs: list[str]) -> str:
    return (f"🔴 Laboratorio: gabbia ferma, nessun segnale stanotte per {_strategie(len(refs))} "
            f"({', '.join(refs)})")


def errors_text(errors: list[tuple[str, str]]) -> str:
    lines = [f"• {ref}: {(msg or 'errore sconosciuto')[:MAX_LINE]}" for ref, msg in errors]
    return ("🟠 Laboratorio: codice in errore stanotte, nessun segnale per "
            f"{_strategie(len(errors))}:\n" + "\n".join(lines))


def warn_text(ref: str) -> str:
    return (f"🟠 Laboratorio: {ref} senza segnali da {BAD_NIGHTS} giorni di borsa: "
            "il CEO decide se chiudere le posizioni")


def ceo_summary(ref: str) -> str:
    return f"{ref} senza segnali da {BAD_NIGHTS} giorni di borsa: decidi se chiudere le posizioni"


def queued_jobs() -> int | None:
    """Job folders the cage has not answered yet (None: no job folder here)."""
    try:
        return sum(1 for d in jobs.LAB_JOBS.iterdir()
                   if (d / "READY").exists() and not (d / "DONE").exists())
    except OSError:
        return None


def _ref_key(ref: str) -> tuple[int, str]:
    tail = ref.rpartition("-")[2]
    return (int(tail) if tail.isdigit() else 0, ref)


class _CageDown(Exception):
    pass


class LabNightly:
    """The worker job «lab nightly»: a pass every TICK_S."""

    def __init__(self, sessionmaker: async_sessionmaker, redis=None, *,
                 clock: Callable[[], datetime] = _utcnow, tick_s: float = TICK_S,
                 heartbeat_max_s: float = HEARTBEAT_MAX_S, wait_s: float = CAGE_WAIT_S,
                 poll_s: float = 1.0):
        self._sm = sessionmaker
        self._redis = redis
        self._clock = clock
        self._tick_s = tick_s
        self._heartbeat_max_s = heartbeat_max_s
        self._wait_s = wait_s
        self._poll_s = poll_s
        self._done: str | None = None  # the local date known done
        self._missed_checked: date | None = None  # the local date whose previous night was checked (review 15/12)

    async def run(self) -> None:
        while True:
            ok = False
            try:
                jobs.sweep()  # leftovers of a dead or stopped worker (at start, then each pass)
                await self.tick()
                ok = True
            except Exception:
                log.exception("lab nightly failed")
            await self._publish_queue()
            if ok:
                await job_tick()  # «Salute del sistema»: last pass that worked
            await asyncio.sleep(self._tick_s)

    async def _publish_queue(self) -> None:
        if self._redis is None:
            return
        try:
            await self._redis.set(QUEUE_KEY, json.dumps(
                {"queued": queued_jobs(), "at": self._clock().isoformat()}), ex=QUEUE_TTL_S)
        except Exception:
            log.debug("lab queue publish failed", exc_info=True)

    async def tick(self) -> None:
        now = self._clock()
        day = night_day(now)
        key = day.isoformat()
        if not due(now):
            await self._check_missed(day)
            return
        if key == self._done:
            return
        async with self._sm() as session:
            if await job_done(session, JOB, key):
                self._done = key
                return
        refs = await self._night(day)
        await self._close(day, refs)
        self._done = key

    async def _check_missed(self, today: date) -> None:
        """Review 15/12: yesterday's night not claimed (the worker off from RUN_AT to midnight) is lost: past days are
        never run. One WARNING a day, when the job has run before (a fresh install misses nothing)."""
        if self._missed_checked == today:
            return
        self._missed_checked = today
        yesterday = (today - timedelta(days=1)).isoformat()
        try:
            async with self._sm() as session:
                if await job_done(session, JOB, yesterday):
                    return
                ran_before = await session.scalar(
                    select(JobRun.key).where(JobRun.job == JOB, JobRun.key < yesterday).limit(1))
        except Exception:
            log.debug("lab nightly: missed night not checked", exc_info=True)
            return
        if ran_before is not None:
            log.warning("lab nightly: the night of %s was not run (worker off from %s to midnight?): its signals "
                        "are missing, past nights are never recovered", yesterday, RUN_AT.strftime("%H:%M"))

    async def _night(self, day: date) -> list[str]:
        """Runs the strategies due tonight; their refs (also the ones already done)."""
        async with self._sm() as session:
            states = await lab_lifecycle(session)
            active = sorted((r for r, st in states.items() if st.active), key=_ref_key)
            rows = {ls.ref: ls for ls in await session.scalars(
                select(LabStrategy).where(LabStrategy.ref.in_(active)))} if active else {}
            done = set(await session.scalars(
                select(LabNight.ref).where(LabNight.day == day, LabNight.ref.in_(active)))) \
                if active else set()
            crypto = await crypto_symbols(session, (
                s for ls in rows.values() for s in (ls.declaration or {}).get("universe") or []))
        due_refs = []
        for ref in active:
            ls = rows.get(ref)
            if ls is None:
                continue
            universe = {s.upper() for s in (ls.declaration or {}).get("universe") or []}
            if runs_on(day, has_crypto=bool(universe & crypto)):
                due_refs.append(ref)
        cage_down = False
        for ref in due_refs:
            if ref in done:
                continue
            if cage_down:
                await self._store(ref, day, GABBIA, "gabbia ferma: strategia non eseguita", {})
                continue
            try:
                status, message, signals = await self._one(rows[ref], day)
            except _CageDown as e:
                cage_down = True
                await self._store(ref, day, GABBIA, str(e), {})
                continue
            await self._store(ref, day, status, message, signals)
            await job_tick()
        return due_refs

    def _check_alive(self) -> None:
        age = jobs.heartbeat_age()
        if age is None or age > self._heartbeat_max_s:
            since = "mai" if age is None else f"da {age:.0f} s"
            raise _CageDown(f"la gabbia non dà segni di vita ({since})")

    async def _one(self, ls: LabStrategy, day: date
                   ) -> tuple[str, str | None, dict[str, tuple[date, str]]]:
        try:
            decl = parse_declaration(ls.declaration)
        except SMTError as e:
            return ERROR, f"dichiarazione non valida: {e.message}", {}
        self._check_alive()
        start = data_start(day - timedelta(days=NIGHT_DAYS), decl.warmup_days)
        job = jobs.job_dir(uuid.uuid4().hex)
        try:
            async with self._sm() as session:
                await build_job_data(session, decl, start, day, job)
            bars = read_job_bars(job)
        except SMTError as e:
            jobs.cleanup(job)
            return ERROR, f"dati non preparati: {e.message}", {}
        except Exception as e:
            jobs.cleanup(job)
            log.exception("lab nightly: data of %s", ls.ref)
            return ERROR, f"dati non preparati: {type(e).__name__}", {}
        except BaseException:  # a cancellation: no half-written job left behind
            jobs.cleanup(job)
            raise
        if not bars:
            jobs.cleanup(job)
            return ERROR, "nessuna barra giornaliera per l'universo", {}
        try:
            jobs.submit(job, ls.code, {"runs": [{"name": "full", "cutoff": None}],
                                       "universe": decl.universe, "start": start.isoformat(),
                                       "end": day.isoformat()}, night=True)
            await self._await_cage(job)
        except BaseException:  # cage down or cancelled: not left for the cage
            jobs.cleanup(job)
            raise
        try:
            results = await jobs.wait(job, 5)
        except SMTError as e:
            return ERROR, e.message, {}
        full = results.get("full") or {}
        if full.get("status") != "ok":
            return ERROR, f"il codice è andato in errore: {full.get('error') or 'sconosciuto'}", {}
        days = {sym: [b.ts.date() for b in bs] for sym, bs in bars.items()}
        raw = full.get("signals") or {}
        try:
            sigs = parse_signals({k: v for k, v in raw.items()
                                  if k in days or k not in decl.universe}
                                 if isinstance(raw, dict) else raw, days)
        except SMTError as e:
            return ERROR, f"segnali non validi: {e.message}", {}
        return NIGHT_OK, None, {sym: (days[sym][-1], sigs[sym][-1])
                                for sym in days if days[sym]}

    async def _await_cage(self, job) -> None:
        """Until DONE: _CageDown when the heartbeat goes stale, when the job is not done
        within the wait once taken (STARTED), or not taken within twice the wait (a busy
        cage finishes its current job first)."""
        t0, started = monotonic(), None
        while not (job / "DONE").exists():
            self._check_alive()
            now = monotonic()
            if started is None and (job / "STARTED").exists():
                started = now
            if started is not None and now - started >= self._wait_s:
                raise _CageDown(f"la gabbia non ha finito in {self._wait_s:g} s")
            if started is None and now - t0 >= 2 * self._wait_s:
                raise _CageDown(f"la gabbia non ha preso il lavoro in {2 * self._wait_s:g} s")
            await job_tick()
            await asyncio.sleep(self._poll_s)

    async def _store(self, ref: str, day: date, status: str, message: str | None,
                     signals: dict[str, tuple[date, str]]) -> None:
        async with self._sm() as session, session.begin():
            for sym, (d, value) in sorted(signals.items()):
                stmt = insert(LabSignal).values(ref=ref, day=d, symbol=sym, signal=value)
                # the time moves only with the signal: the Laboratorio's trials act on what is new since
                # their last evaluation (`lab.prove.segnali`), never twice on the same bar's signal
                await session.execute(stmt.on_conflict_do_update(
                    index_elements=[LabSignal.ref, LabSignal.day, LabSignal.symbol],
                    set_={"signal": stmt.excluded.signal, "computed_at": datetime.now(UTC)},
                    where=LabSignal.signal != stmt.excluded.signal))
            await session.execute(insert(LabNight).values(
                ref=ref, day=day, status=status, message=message).on_conflict_do_nothing())

    async def _close(self, day: date, refs: list[str]) -> None:
        """Claims the day and sends tonight's messages (once)."""
        async with self._sm() as session, session.begin():
            if not await run_job_once(session, JOB, day.isoformat()):
                return
            if not refs:
                return
            nights = {n.ref: n for n in await session.scalars(
                select(LabNight).where(LabNight.day == day, LabNight.ref.in_(refs)))}
            down = [r for r in refs if r in nights and nights[r].status == GABBIA]
            errors = [(r, nights[r].message or "") for r in refs
                      if r in nights and nights[r].status == ERROR]
            texts = []
            if down:
                texts.append(cage_down_text(down))
            if errors:
                texts.append(errors_text(errors))
            for ref in refs:
                if ref not in nights or nights[ref].status == NIGHT_OK:
                    continue
                last = list(await session.scalars(
                    select(LabNight.status).where(LabNight.ref == ref, LabNight.day <= day)
                    .order_by(LabNight.day.desc()).limit(BAD_NIGHTS + 1)))
                if bad_streak(last) != BAD_NIGHTS:
                    continue
                record_activity(session, ActivityDraft(
                    "lab.no_signals", ActivityLevel.warning, False, ceo_summary(ref),
                    {"ref": ref, "day": day.isoformat(), "nights": BAD_NIGHTS}),
                    portfolio_id=None, agent_id=None)
                texts.append(warn_text(ref))
            for t in texts:
                for part, entities in split_message(t):
                    await enqueue(session, source=SOURCE, category=CATEGORY,
                                  level=ActivityLevel.warning, text=part, entities=entities)


__all__ = [
    "BAD_NIGHTS",
    "ERROR",
    "GABBIA",
    "HEARTBEAT_MAX_S",
    "JOB",
    "NIGHT_OK",
    "QUEUE_KEY",
    "RUN_AT",
    "TICK_S",
    "LabNightly",
    "bad_streak",
    "cage_down_text",
    "crypto_symbols",
    "due",
    "errors_text",
    "last_due_night",
    "night_day",
    "queued_jobs",
    "runs_on",
    "warn_text",
]
