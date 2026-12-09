"""The worker job of the podcast (behind the startup gate): every TICK_S, for each edition (`edizioni`), from its
`ora` (Rome) on a trading day of its market (`market_hours.session_on`, manual closures included), while the
switches «podcast» and the edition's («podcast_ita» / «podcast_usa») are on (page «Elaborazioni GPU», on by
default) and Telegram is ready: one episode generated and sent, claimed
once per (podcast.<edizione>, date) in `job_runs` in the sending transaction (a restart never sends twice).

A worker that comes back after the edition's `limite` skips the day (logged). The first attempt that ends without
audio (voice service down) is not sent: a second one follows RETRY_S later; the last attempt (the second, or one
starting less than LAST_CALL before `limite`) sends the written summary when the audio is still missing."""

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.instruments import market_hours
from smtrading.jobs.runs import job_done, run_job_once
from smtrading.newsllm import settings as gpu_settings
from smtrading.podcast.edizioni import EDIZIONI, Edizione
from smtrading.podcast.servizio import genera
from smtrading.telegram.config import is_ready, load_config
from smtrading.worker.jobstate import job_tick

log = logging.getLogger(__name__)

ROME = ZoneInfo("Europe/Rome")
TICK_S = 30
RETRY_S = 300
LAST_CALL = timedelta(minutes=12)
MAX_ATTEMPTS = 2


def job_name(ed: Edizione) -> str:
    return f"podcast.{ed.codice}"


def trading_day(ed: Edizione, d: date) -> bool:
    try:
        return market_hours.session_on(ed.calendario, d) is not None
    except Exception:
        log.warning("podcast: calendar of %s not readable for %s", ed.calendario, d, exc_info=True)
        return d.weekday() < 5


def due(ed: Edizione, local: datetime) -> str:
    """«prima» before `ora`, «tardi» from `limite`, «ora» in between (Rome local time)."""
    t = local.timetz().replace(tzinfo=None)
    if t < ed.ora:
        return "prima"
    if t >= ed.limite:
        return "tardi"
    return "ora"


class PodcastJob:
    def __init__(self, sm: async_sessionmaker[AsyncSession], redis: Any, qs: Any, http: httpx.AsyncClient, *,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC), tick_s: float = TICK_S,
                 generate=genera) -> None:
        self._sm, self._redis, self._qs, self._http = sm, redis, qs, http
        self._clock = clock
        self._tick_s = tick_s
        self._genera = generate
        self._done: set[tuple[str, str]] = set()
        self._attempts: dict[tuple[str, str], tuple[int, datetime]] = {}

    async def run(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:
                log.warning("podcast job: tick failed", exc_info=True)
            await job_tick()
            await asyncio.sleep(self._tick_s)

    async def tick(self) -> list[str]:
        """The editions acted on in this tick (for the tests)."""
        now = self._clock()
        local = now.astimezone(ROME)
        acted = []
        for ed in EDIZIONI.values():
            key = (job_name(ed), local.date().isoformat())
            if key in self._done:
                continue
            when = due(ed, local)
            if when == "prima":
                continue
            if not trading_day(ed, local.date()):
                self._done.add(key)
                continue
            async with self._sm() as s:
                if await job_done(s, *key):
                    self._done.add(key)
                    continue
                sw = await gpu_settings.load_switches(s)
                if not (sw.get("podcast", True) and sw.get(f"podcast_{ed.codice}", True)):
                    continue  # switched off: checked again next tick (on before `limite`: it goes out)
                ready = is_ready(await load_config(s))
            if when == "tardi":
                log.warning("podcast %s of %s skipped: not sent before %s", ed.codice, key[1],
                            ed.limite.strftime("%H:%M"))
                self._done.add(key)
                continue
            if not ready:
                continue
            n, last = self._attempts.get(key, (0, now - timedelta(seconds=RETRY_S)))
            if n >= MAX_ATTEMPTS or now - last < timedelta(seconds=RETRY_S):
                continue
            last_call = n + 1 >= MAX_ATTEMPTS or (local + LAST_CALL).time() >= ed.limite
            self._attempts[key] = (n + 1, now)

            async def claim(s: AsyncSession, key=key) -> bool:
                return await run_job_once(s, *key)

            esito = await self._genera(self._sm, self._redis, self._qs, self._http, ed, now, invia=True,
                                       origine="programma", claim=claim, testo_se_muto=last_call)
            acted.append(ed.codice)
            if esito.stato != "errore" or last_call:
                self._done.add(key)
        return acted
