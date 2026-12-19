"""The worker job «resoconto mensile» (behind the startup gate): with its switch on («Elaborazioni GPU»,
`resoconto_mensile`, OFF by default) on the first day of the month from ALLE (Rome) it prepares the PDF of the month
just closed and queues one Telegram message saying it is ready; a worker that was down tries up to the end of day
FINO_AL. It needs neither the local model nor its master switch: without them the comment is made of fixed sentences.

Once per month: the PDF is claimed in `job_runs` (JOB, key «2026-12») in the transaction that stores it, the message
(JOB_AVVISO) in the transaction of its outbox row; two workers, or a restart, never send two. Telegram not ready: the
PDF stays on the page and the message goes out at a later pass, within the same days.

A rate, an index or its last close not there yet (`dati.mancanti`): nothing is stored or sent, it tries again; from
ALLE of day FINO_AL the report goes out anyway, saying what is missing. Tries after missing data or a failure are
5, 10, 20, 40 and then 60 minutes apart (kept in the settings: a restart does not start again), and both are in the
state the page shows and in the pass («Salute del sistema»)."""

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.activity.models import ActivityLevel
from smtrading.common.config import get_settings
from smtrading.jobs.runs import job_done, run_job_once
from smtrading.newsllm import settings as gpu_settings
from smtrading.resoconto import servizio
from smtrading.resoconto.dati import SCORSO, mese
from smtrading.telegram.config import is_ready, load_config
from smtrading.telegram.outbox import enqueue
from smtrading.worker.jobstate import job_tick

log = logging.getLogger(__name__)

SWITCH = "resoconto_mensile"
JOB = "resoconto.mensile"
JOB_AVVISO = "resoconto.mensile.avviso"
CATEGORY = "monthly"
SOURCE = "system:sorv"
ALLE = time(7, 30)
FINO_AL = 3  # the last day of the month a missed report is still prepared by itself
TICK_S = 300
ATTESA_MIN, ATTESA_MAX = timedelta(minutes=5), timedelta(hours=1)


class ResocontoMensileJob:
    def __init__(self, sm: async_sessionmaker[AsyncSession], redis: Any, router: Any, *,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC), tz: str | None = None,
                 tick_s: float = TICK_S) -> None:
        self._sm, self._redis, self._router, self._clock = sm, redis, router, clock
        self._zone = ZoneInfo(tz or get_settings().tz)
        self._tick_s = tick_s

    async def run(self) -> None:
        while True:
            info = None
            try:
                esito = await self.tick()
                if esito.startswith("in attesa"):
                    info = {"avviso": f"resoconto mensile {esito}"}
            except Exception as e:
                log.exception("resoconto mensile: pass failed")
                info = {"errore": f"resoconto mensile non preparato ({type(e).__name__}): nuovo tentativo fra poco"}
            await job_tick(info)
            await asyncio.sleep(self._tick_s)

    async def tick(self) -> str:
        """What this pass did: spento | fuori orario | già fatto | preparato | avvisato | telegram non pronto |
        in attesa …"""
        now = self._clock()
        local = now.astimezone(self._zone)
        if local.day > FINO_AL or (local.day == 1 and local.time() < ALLE):
            return "fuori orario"
        m = mese(SCORSO, local.date())
        async with self._sm() as s:
            if not (await gpu_settings.load_switches(s))[SWITCH]:
                return "spento"
            fatto = await job_done(s, JOB, m.chiave)
            avvisato = await job_done(s, JOB_AVVISO, m.chiave)
            attesa = await servizio.load_attesa(s, m)
        if fatto and avvisato:
            return "già fatto"
        if not fatto:
            if attesa and now < datetime.fromisoformat(attesa["prossimo"]):
                return attesa["esito"]
            scadenza = datetime.combine(local.date().replace(day=FINO_AL), ALLE, tzinfo=self._zone)
            n = int(attesa.get("tentativi", 0))
            prossimo = now + min(ATTESA_MIN * 2 ** min(n, 10), ATTESA_MAX)
            try:
                pronto = await servizio.prepara(self._sm, self._redis, self._router, m, now, self._zone,
                                                completo=now < scadenza)
                async with self._sm() as s, s.begin():
                    if await run_job_once(s, JOB, m.chiave):  # else another worker stored it meanwhile
                        await servizio.salva(s, pronto, "programma")
                        await servizio.save_stato(s, "ok", now, mese=m.chiave)
            except servizio.DatiMancanti as e:
                esito = f"in attesa di dati: {e}"
                async with self._sm() as s, s.begin():
                    await servizio.save_attesa(s, m, n + 1, min(prossimo, scadenza.astimezone(UTC)), esito)
                    await servizio.save_stato(s, "attesa", now, mese=m.chiave, manca=e.voci)
                return esito
            except Exception as e:
                async with self._sm() as s, s.begin():
                    await servizio.save_attesa(s, m, n + 1, prossimo, "in attesa di riprovare dopo un errore")
                    await servizio.save_stato(s, "errore", now, mese=m.chiave, errore=type(e).__name__)
                raise
        return "avvisato" if await self._avvisa(m) else "telegram non pronto" if fatto else "preparato"

    async def _avvisa(self, m: Any) -> bool:
        async with self._sm() as s, s.begin():
            cfg = await load_config(s)
            row = await servizio.salvato(s, m)
            if not is_ready(cfg) or row is None or not await run_job_once(s, JOB_AVVISO, m.chiave):
                return False
            await enqueue(s, source=SOURCE, category=CATEGORY, level=ActivityLevel.info,
                          text=servizio.messaggio(m.nome, row.sintesi), cfg=cfg)
        return True
