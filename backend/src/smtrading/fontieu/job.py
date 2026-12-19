"""The worker job «fonti europee» (behind the startup gate): a step every CHECK_S.

- the use's switch `fonti_eu` off → nothing at all (no feed, no model);
- a collection due (RACCOLTA_S after the last one) → the sources switched on (`raccolta.raccogli`); none on: nothing
  is read; a source waiting (`attese`: after a failure longer each time, or slower by its own interval) is left for
  later and keeps its last outcome, the failures in a row and the time of the next try told in its `errore`;
- then the translation, when the local model's master switch is on and a model is chosen for `fonti_eu`
  (`traduzione.traduci`, at most PER_STEP items); without a model the state says «modello non scelto».

State (`settings.STATE_KEY`): `ultima_raccolta_at`, `raccolta` {at, fonti: {codice: {voci, nuove, errore}},
attese: {codice: {falliti, dopo, url, accensione, guasto}}},
`traduzione` {at, tradotte, errori, esito}. Nothing raises out of `run`."""

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.common.rete_pubblica import TrasportoPubblico
from smtrading.fontieu import attese, raccolta, traduzione
from smtrading.fontieu import settings as fs
from smtrading.fontieu.fonti import Fonte
from smtrading.newsllm import settings as llm_settings
from smtrading.worker.jobstate import job_tick

log = logging.getLogger(__name__)

CHECK_S = 60
RACCOLTA_S = 15 * 60
PER_STEP = 10
ROME = ZoneInfo("Europe/Rome")


def _client() -> httpx.AsyncClient:
    """Every address checked, at each redirect too: never the home network (`common.rete_pubblica`)."""
    return httpx.AsyncClient(transport=TrasportoPubblico())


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

    async def _raccogli(self, http: httpx.AsyncClient, sources: list[Fonte], prima: Any, now: datetime,
                        accensioni: dict[str, int]) -> tuple[dict[str, Any], dict[str, Any], int]:
        """(the outcome of every source on, the waits, the new items): the sources waiting keep their last outcome; a
        source switched off loses its wait. When the whole collection was without network (`attese.rete_nostra`) no
        source pays for it."""
        prima = prima if isinstance(prima, dict) else {}
        vecchie = prima.get("attese") if isinstance(prima.get("attese"), dict) else {}
        ultime = prima.get("fonti") if isinstance(prima.get("fonti"), dict) else {}
        ferme = {f.codice for f in sources if attese.in_attesa(vecchie.get(f.codice), f, now, accensione=accensioni.get(f.codice, 0))}
        esiti = await raccolta.raccogli(self._sm, self._redis, http, [f for f in sources if f.codice not in ferme], now)
        nostra = attese.rete_nostra((urlsplit(f.url).netloc, esiti[f.codice]) for f in sources if f.codice in esiti)
        out: dict[str, Any] = {}
        att: dict[str, Any] = {}
        for f in sources:
            if f.codice in ferme:
                att[f.codice] = vecchie[f.codice]
                if f.codice in ultime:
                    out[f.codice] = ultime[f.codice]
                continue
            if f.codice not in esiti:
                continue
            e = dict(esiti[f.codice])
            a = None if nostra else attese.prossima(f, e, vecchie.get(f.codice), now,
                                                    accensione=accensioni.get(f.codice, 0))
            if a is not None:
                att[f.codice] = a
                if a["falliti"]:
                    dalle = datetime.fromisoformat(a["dopo"]).astimezone(ROME)
                    e["errore"] = (f"{e['errore']} — {a['falliti']} error{'e' if a['falliti'] == 1 else 'i'} di fila, "
                                   f"riprovo dalle {dalle:%H:%M}")
            elif nostra:
                e["errore"] = f"{e['errore']} — nessun sito raggiungibile, riprovo alla prossima raccolta"
            out[f.codice] = e
        return out, att, sum(e["nuove"] for e in esiti.values())

    async def tick(self) -> dict[str, Any] | None:
        now = self._clock()
        async with self._sm() as s:
            sw = await fs.load_switches(s)
            if not sw[fs.MASTER]:
                return None
            state = await fs.load_state(s)
            sources = await fs.active_sources(s)
            accensioni = await fs.load_accensioni(s)
            master = (await llm_settings.load_switches(s))[llm_settings.MASTER]
        result: dict[str, Any] = {}
        last = _ts(state.get("ultima_raccolta_at"))
        if last is None or abs(now - last) >= timedelta(seconds=RACCOLTA_S):  # abs: a clock that was ahead
            async with client_factory() as http:
                fonti, att, nuove = await self._raccogli(http, sources, state.get("raccolta"), now, accensioni)
            state["ultima_raccolta_at"] = _iso(now)
            state["raccolta"] = {"at": _iso(now), "fonti": fonti, "attese": att}
            result["raccolta"] = nuove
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
