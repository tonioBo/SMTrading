"""The worker job «fonti europee» (behind the startup gate): a step every CHECK_S.

- the use's switch `fonti_eu` off → nothing at all (no feed, no model);
- a collection due (RACCOLTA_S after the last one) → the sources switched on (`raccolta.raccogli`); none on: nothing
  is read;
- then the translation, when the local model's master switch is on and a model is chosen for `fonti_eu`
  (`traduzione.traduci`, at most PER_STEP items); without a model the state says «modello non scelto».

State (`settings.STATE_KEY`): `ultima_raccolta_at`, `raccolta` {at, fonti: {codice: {voci, nuove, errore}}},
`traduzione` {at, tradotte, errori, esito}. Nothing raises out of `run`."""

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.fontieu import raccolta, traduzione
from smtrading.fontieu import settings as fs
from smtrading.newsllm import settings as llm_settings
from smtrading.worker.jobstate import job_tick

log = logging.getLogger(__name__)

CHECK_S = 60
RACCOLTA_S = 15 * 60
PER_STEP = 10


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(follow_redirects=True)


# the HTTP client of the feeds (tests put a fake transport here)
client_factory: Callable[[], httpx.AsyncClient] = _client


def _iso(t: datetime) -> str:
    return t.astimezone(UTC).isoformat()


def _ts(v: Any) -> datetime | None:
    if not isinstance(v, str):
        return None
    try:
        t = datetime.fromisoformat(v)
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


class FontiEuJob:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], redis: Any, *,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC), check_s: float = CHECK_S) -> None:
        self._sm = sessionmaker
        self._redis = redis
        self._clock = clock
        self._check_s = check_s

    async def run(self) -> None:
        while True:
            await self.safe_tick()
            await job_tick()
            await asyncio.sleep(self._check_s)

    async def safe_tick(self) -> dict[str, Any] | None:
        try:
            return await self.tick()
        except Exception:
            log.warning("fonti europee: tick failed", exc_info=True)
            return None

    async def tick(self) -> dict[str, Any] | None:
        now = self._clock()
        async with self._sm() as s:
            sw = await fs.load_switches(s)
            if not sw[fs.MASTER]:
                return None
            state = await fs.load_state(s)
            sources = await fs.active_sources(s)
            master = (await llm_settings.load_switches(s))[llm_settings.MASTER]
        result: dict[str, Any] = {}
        last = _ts(state.get("ultima_raccolta_at"))
        if last is None or now - last >= timedelta(seconds=RACCOLTA_S):
            async with client_factory() as http:
                esiti = await raccolta.raccogli(self._sm, self._redis, http, sources, now)
            state["ultima_raccolta_at"] = _iso(now)
            state["raccolta"] = {"at": _iso(now), "fonti": esiti}
            result["raccolta"] = sum(e["nuove"] for e in esiti.values())
        if master:
            res = await traduzione.traduci(self._sm, self._redis, now=now, limit=PER_STEP)
            if res.tradotte or res.errori or res.error:
                state["traduzione"] = {"at": _iso(now), "tradotte": res.tradotte, "errori": res.errori,
                                       "esito": res.error or "ok"}
            result["tradotte"] = res.tradotte
        else:
            state["traduzione"] = {"at": _iso(now), "tradotte": 0, "errori": 0, "esito": "modello locale spento"}
        async with self._sm() as s:
            await fs.save_state(s, state)
            await s.commit()
        return result
