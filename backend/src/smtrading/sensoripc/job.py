"""The worker job «sensori pc» (behind the startup gate): every CHECK_S one GET of LibreHardwareMonitor's
`data.json` on the Windows host (`settings.sensori_url`, default http://host.docker.internal:8085; at most
TIMEOUT_S), stored as a `pc_sensor_snapshots` row — the readings older than RETENTION deleted in the same
transaction — and the alerts' state machine (`allarmi`) stepped, its messages queued for Telegram (`system:sorv`,
category `system`, one message per reading). Its state lives in `app_settings["sensori_pc_allarmi"]`.

A reader that does not answer is a row with `ok` false and `errore` («non raggiungibile» …); the job never raises out
of `run`. Read only toward the PC: one HTTP GET, nothing else."""

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.common.config import get_settings
from smtrading.risk.models import AppSetting
from smtrading.sensoripc import allarmi, lettura, servizio
from smtrading.sensoripc.models import PcSensorSnapshot
from smtrading.telegram.outbox import enqueue
from smtrading.worker.jobstate import job_tick

log = logging.getLogger(__name__)

JOB = "sensori pc"
CHECK_S = 300
TIMEOUT_S = 5.0
RETENTION = timedelta(days=7)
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
            pruned = (await session.execute(
                delete(PcSensorSnapshot).where(PcSensorSnapshot.letto_at < now - RETENTION))).rowcount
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
        return {"ok": sensori is not None, "errore": errore, "eliminate": pruned or 0, "avvisi": len(avvisi)}
