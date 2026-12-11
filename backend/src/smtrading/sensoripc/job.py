"""The worker job «sensori pc» (behind the startup gate): every CHECK_S (a minute) one GET of LibreHardwareMonitor's
`data.json` on the Windows host (`settings.sensori_url`, default http://host.docker.internal:8085; at most
TIMEOUT_S), stored as a `pc_sensor_snapshots` row and the alerts' state machine (`allarmi`) stepped, its messages
queued for Telegram (`system:sorv`, category `system`, one message per reading). Its state lives in
`app_settings["sensori_pc_allarmi"]`.

The history is thinned in the same transaction (`compatta`), so that a reading a minute stays small:

- the last FULL_FOR (24 hours): every reading, whole (all the shown sensors, ~15 KB a row);
- older: only the key values (`valori`, ~1 KB; `sensori` set to null), one reading per BUCKET_RECENT (5 minutes)
  up to THIN_AFTER (7 days), then one per BUCKET_OLD (15 minutes);
- older than RETENTION (30 days): deleted.

Of a bucket the earliest good reading is kept (a failed one only when the bucket has no good one).

A reader that does not answer is a row with `ok` false and `errore` («non raggiungibile» …); the job never raises out
of `run`. Read only toward the PC: one HTTP GET, nothing else."""

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import delete, func, null, select, update
from sqlalchemy.dialects.postgresql import distinct_on, insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.common.config import get_settings
from smtrading.risk.models import AppSetting
from smtrading.sensoripc import allarmi, lettura, servizio
from smtrading.sensoripc.models import PcSensorSnapshot
from smtrading.telegram.outbox import enqueue
from smtrading.worker.jobstate import job_tick

log = logging.getLogger(__name__)

JOB = "sensori pc"
CHECK_S = 60
TIMEOUT_S = 5.0
FULL_FOR = timedelta(hours=24)
BUCKET_RECENT = timedelta(minutes=5)
THIN_AFTER = timedelta(days=7)
BUCKET_OLD = timedelta(minutes=15)
RETENTION = timedelta(days=30)
STATE_KEY = "sensori_pc_allarmi"
DEFAULT_URL = "http://host.docker.internal:8085"
MAX_ERROR = 300


async def leggi(http: httpx.AsyncClient, base_url: str) -> tuple[list[lettura.Sensore] | None, str | None]:
    """(sensors, None) or (None, why not)."""
    try:
        r = await http.get(base_url.rstrip("/") + "/data.json", timeout=TIMEOUT_S)
    except httpx.TimeoutException:
        return None, f"tempo scaduto dopo {TIMEOUT_S:.0f} s"
    except httpx.HTTPError as e:
        return None, f"connessione non riuscita ({type(e).__name__})"
    if r.status_code != 200:
        return None, f"risposta HTTP {r.status_code}"
    try:
        data = r.json()
    except ValueError:
        return None, "risposta non valida (non è JSON)"
    sensori = lettura.leggi(data)
    if not sensori:
        return None, "risposta senza sensori"
    return sensori, None


async def _thin(session: AsyncSession, older_than: datetime, newer_than: datetime | None, bucket: timedelta) -> int:
    """Keeps one reading per `bucket` among those in [newer_than, older_than); returns how many were deleted."""
    t = PcSensorSnapshot
    where = [t.letto_at < older_than] + ([t.letto_at >= newer_than] if newer_than is not None else [])
    key = func.floor(func.extract("epoch", t.letto_at) / bucket.total_seconds())
    keep = select(t.id).where(*where).ext(distinct_on(key)).order_by(key, t.ok.desc(), t.letto_at, t.id)
    return (await session.execute(delete(t).where(*where, t.id.not_in(keep)))).rowcount or 0


async def compatta(session: AsyncSession, now: datetime) -> dict[str, int]:
    """The history thinned (see the module): {eliminate: rows deleted, compattate: rows reduced to their values}."""
    t = PcSensorSnapshot
    deleted = (await session.execute(delete(t).where(t.letto_at < now - RETENTION))).rowcount or 0
    deleted += await _thin(session, now - FULL_FOR, now - THIN_AFTER, BUCKET_RECENT)
    deleted += await _thin(session, now - THIN_AFTER, None, BUCKET_OLD)
    reduced = (await session.execute(
        update(t).where(t.letto_at < now - FULL_FOR, t.sensori.is_not(None)).values(sensori=null()))).rowcount or 0
    return {"eliminate": deleted, "compattate": reduced}


class SensoriPcJob:
    def __init__(self, sessionmaker: async_sessionmaker, http: httpx.AsyncClient, *, base_url: str | None = None,
                 clock: Callable[[], datetime] | None = None, interval_s: float = CHECK_S) -> None:
        self._sm = sessionmaker
        self._http = http
        self._base_url = base_url or getattr(get_settings(), "sensori_url", None) or DEFAULT_URL
        self._clock = clock or (lambda: datetime.now(UTC))
        self._interval_s = interval_s

    async def run(self) -> None:
        while True:
            try:
                await self.tick()
                await job_tick()
            except Exception:
                log.warning("sensori pc failed; retrying in %ss", self._interval_s, exc_info=True)
            await asyncio.sleep(self._interval_s)

    async def tick(self) -> dict[str, Any]:
        sensori, errore = await leggi(self._http, self._base_url)
        now = self._clock()
        if errore:
            log.info("sensori pc: %s", errore)
        async with self._sm() as session, session.begin():
            session.add(PcSensorSnapshot(
                letto_at=now, ok=sensori is not None, errore=(errore or "")[:MAX_ERROR] or None,
                sensori=[s.to_dict() for s in sensori if not s.nascosto] if sensori is not None else None,
                valori=servizio.valori_chiave(sensori) if sensori is not None else None))
            thinned = await compatta(session, now)
            await session.execute(insert(AppSetting).values(key=STATE_KEY, value=allarmi.fresh_state())
                                  .on_conflict_do_nothing(index_elements=["key"]))
            state = allarmi.load(await session.scalar(
                select(AppSetting.value).where(AppSetting.key == STATE_KEY).with_for_update()))
            avvisi = allarmi.step(state, now, sensori, errore)
            message = allarmi.componi(avvisi)
            if message is not None:
                level, text = message
                await enqueue(session, source="system:sorv", category="system", level=level, text=text)
                log.warning("sensori pc: %s", "; ".join(a.chiave for a in avvisi))
            await session.execute(insert(AppSetting).values(key=STATE_KEY, value=state)
                                  .on_conflict_do_update(index_elements=["key"], set_={"value": state}))
        return {"ok": sensori is not None, "errore": errore, **thinned, "avvisi": len(avvisi)}
