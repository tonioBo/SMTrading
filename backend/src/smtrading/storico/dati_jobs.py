"""The worker's «storico dati» job: the light collector of the «storico dei dati» (`storico.dati`), on top of the
write-through of what agents, portal and warm-up already read.

Every CHECK_S (Rome time), each step when due (its last run in Redis, `LAST_KEY` + step, so a restart does not
repeat it):
- `notizie reali` (review 15/12), every PRIORITY_EVERY in the same window and before the rotation: the news of the
  titles of the real-money accounts (REA, RIT: held, with an open order, or with an entry signal; at most
  PRIORITY_MAX), through the router like the rotation;
- `notizie`, every NEWS_EVERY between NEWS_FROM and NEWS_TO, every day: the news of NEWS_SYMBOLS symbols the price
  stream follows (`md:tracked`, in turn: a cursor in Redis; the real-money titles left out, read above) through the
  market-data router (its cache, rate limits and providers: the answers reach the history through the router's own
  write-through), plus the RSS feeds of the `rssnews` connector (two requests, when the connector is on and under its
  rate limit);
- `mondo`, every GDELT_EVERY in the same window: one GDELT search on the world economy (WORLD_QUERY, the last day,
  in English), through the connector like a tool call (its spacing of one request every 5 seconds and its cooldown
  after a 429: during the cooldown nothing is asked);
- `istantanea`, once a day from SNAPSHOT_AT, weekends included: `get_macro`'s three sources, the Fear & Greed index,
  the VIX, the CFTC positions, the Polymarket topics and ForexFactory's week (cached reads cost nothing; the
  answers reach the history through the sources' write-through). Kalshi is never read here (its terms forbid AI
  use);
- `recupero`, in the night window [NIGHT_FROM, NIGHT_TO): the past of the macro series, one item every
  BACKFILL_EVERY (FRED: one series from BACKFILL_FROM; ECB: one group, spaced as the portal asks; Eurostat: one
  indicator), resumable in `macro_backfill` (`done`, or `error` after MAX_ATTEMPTS). FRED without its key: the item
  waits (note «manca la chiave»), never counted as an attempt.

Requests a day (04/12/2026): about 256 news reads of the router (8 symbols × 32 passes, most from its 5-minute
cache or one provider call each), plus (15/12) about 96 passes × the real-money titles (about 10 today: some 1,000
reads, one provider call each, counted and capped by the router's per-minute bucket and hourly/daily quotas), 64 RSS requests, about 6 GDELT searches (two requests each), about 25 snapshot
requests (most already cached by the warm-up on weekdays); the backfill is 19 requests once. Nothing here places an
order or calls Sestante. Nothing runs with SMT_STORICO_PREZZI=false (no writer to keep the rows)."""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.common.errors import SMTError
from smtrading.datasources import ecb, eurostat, fred
from smtrading.datasources.base import NotConfigured, _plain, _q
from smtrading.datasources.gateway import open_source
from smtrading.datasources.polymarket import TOPICS_QUERIES
from smtrading.storico import dati, runtime
from smtrading.storico.dati_models import MacroBackfill

log = logging.getLogger("smtrading.storico")

ROME = ZoneInfo("Europe/Rome")
CHECK_S = 60
NEWS_FROM, NEWS_TO = time(7, 0), time(23, 0)
NEWS_EVERY = timedelta(minutes=30)
NEWS_SYMBOLS = 8
# review 15/12: the titles of the real-money accounts (held, open orders, entry signals: `newsllm.alerts.
# real_money_symbols`) are read first, every PRIORITY_EVERY, and left out of the rotation; at most PRIORITY_MAX of them
PRIORITY_EVERY = timedelta(minutes=10)
PRIORITY_MAX = 30
NEWS_LIMIT = 20
GDELT_EVERY = timedelta(hours=3)
WORLD_QUERY = '(economy OR inflation OR "central bank" OR "stock market")'
WORLD_LIMIT = 75
SNAPSHOT_AT = time(23, 15)
NIGHT_FROM, NIGHT_TO = time(1, 0), time(6, 0)
BACKFILL_EVERY = timedelta(minutes=10)
BACKFILL_FROM = "2000-01-01"
MAX_ATTEMPTS = 3
READ_CAP_S = 90.0
LAST_KEY = "storico:dati:ultimo:"  # + step: ISO time of its last run
CURSOR_KEY = "storico:dati:notizie:cursore"
STATE_KEY = "storico:dati:lavoro"  # JSON: the last run of each step, for the services page
NO_KEY = "manca la chiave FRED: in attesa"


# --- the macro backfill's items ------------------------------------------------------------------------------------


def backfill_items() -> list[tuple[str, str]]:
    """(source, item): FRED series, ECB groups, Eurostat indicators."""
    return ([("fred", s.id) for s in fred.SERIES] + [("ecb", flow) for flow, _ in ecb.GROUPS]
            + [("eurostat", i.id) for i in eurostat.INDICATORS])


def _since_period(frequency: str) -> str:
    return "2000-Q1" if frequency == "trimestrale" else "2000-01"


async def backfill_rows(src: Any, source: str, item: str) -> list[dict]:
    """The rows of one backfill item, read from `src` (the connector opened by the caller)."""
    rows: list[dict | None] = []
    if source == "fred":
        s = next(x for x in fred.SERIES if x.id == item)
        for period, v in await src.history(s, BACKFILL_FROM):
            rows.append(dati.macro_row("fred", s.id, period, _plain(_q(v, s.places)), s.unit, s.frequency))
    elif source == "ecb":
        series = {s.id: s for s in ecb.SERIES}
        for sid, pts in (await src.history(item, BACKFILL_FROM)).items():
            s = series[sid]
            rows += [dati.macro_row("ecb", sid, p, _plain(_q(Decimal(v), s.places)), s.unit, s.frequency)
                     for p, v in pts]
    else:
        ind = next(x for x in eurostat.INDICATORS if x.id == item)
        for sid, pts in (await src.history(ind, _since_period(ind.frequency))).items():
            rows += [dati.macro_row("eurostat", sid, p, _plain(_q(Decimal(v), ind.places)), ind.unit, ind.frequency)
                     for p, v in pts]
    return [r for r in rows if r]


async def _set_item(session: AsyncSession, source: str, item: str, **values: Any) -> None:
    stmt = insert(MacroBackfill).values(source=source, item=item, **values)
    await session.execute(stmt.on_conflict_do_update(index_elements=["source", "item"],
                                                     set_={**values, "updated_at": datetime.now(UTC)}))


async def next_item(session: AsyncSession) -> tuple[str, str] | None:
    """The first item not done, not given up and not waiting for the FRED key."""
    rows = {(r.source, r.item): r for r in (await session.scalars(select(MacroBackfill))).all()}
    for key in backfill_items():
        r = rows.get(key)
        if r is None or (r.status == "pending" and r.note != NO_KEY):
            return key
    for key in backfill_items():  # the FRED key may have arrived: try the waiting ones again
        r = rows.get(key)
        if r is not None and r.status == "pending" and r.note == NO_KEY:
            return key
    return None


async def backfill_one(sessionmaker: async_sessionmaker[AsyncSession], redis: Any) -> dict | None:
    """One item of the macro backfill: its rows written directly (the writer's queue is for the live reads)."""
    async with sessionmaker() as session:
        key = await next_item(session)
    if key is None:
        return None
    source, item = key
    out: dict[str, Any] = {"fonte": source, "voce": item}
    try:
        async with sessionmaker() as session, open_source(session, sessionmaker, redis, source) as src:
            rows = await asyncio.wait_for(backfill_rows(src, source, item), READ_CAP_S)
    except SMTError as e:
        reason = (e.details or {}).get("reason")
        if reason == "not_configured":
            async with sessionmaker() as session:
                await _set_item(session, source, item, status="pending", note=NO_KEY)
                await session.commit()
            return {**out, "esito": "in attesa"}
        return await _failed(sessionmaker, source, item, e.message, out)
    except (TimeoutError, NotConfigured, Exception) as e:  # noqa: BLE001  one item never stops the job
        return await _failed(sessionmaker, source, item, type(e).__name__, out)
    async with sessionmaker() as session:
        n = await dati.write_macro(session, rows)
        row = await session.get(MacroBackfill, (source, item))
        await _set_item(session, source, item, status="done", rows=len(rows), note=None,
                        attempts=(row.attempts if row else 0) + 1)
        await session.commit()
    await dati_counted(redis, n)
    return {**out, "esito": "fatto", "righe": len(rows)}


async def dati_counted(redis: Any, n: int) -> None:
    from smtrading.flow import pulses
    from smtrading.storico.writer import count_rows

    await count_rows(redis, "macro", n)
    if n > 0:
        await pulses.add(redis, pulses.STORICO_D, "ds", "macro", n=n)


async def _failed(sessionmaker, source: str, item: str, message: str, out: dict) -> dict:
    async with sessionmaker() as session:
        row = await session.get(MacroBackfill, (source, item))
        attempts = (row.attempts if row else 0) + 1
        await _set_item(session, source, item, attempts=attempts, note=message[:300],
                        status="error" if attempts >= MAX_ATTEMPTS else "pending")
        await session.commit()
    log.warning("storico dati: backfill %s %s failed (%s)", source, item, message)
    return {**out, "esito": "errore", "messaggio": message[:200]}


# --- the job ------------------------------------------------------------------------------------------------------


def _s(v: Any) -> str:
    return v.decode() if isinstance(v, bytes) else str(v)


SNAPSHOT_READS: tuple[tuple[str, str, Callable[[Any], Awaitable[Any]]], ...] = (
    ("macro us", "fred", lambda s: s.snapshot()),
    ("macro BCE", "ecb", lambda s: s.snapshot()),
    ("macro Eurostat", "eurostat", lambda s: s.snapshot()),
    ("fear & greed", "feargreed", lambda s: s.index(30)),
    ("VIX", "cboe", lambda s: s.vix(10)),
    ("posizioni CFTC", "cftc", lambda s: s.positions()),
    ("calendario", "forexfactory", lambda s: s.week()),
    *((f"previsioni {t}", "polymarket", lambda s, t=t: s.markets(t, 50)) for t in TOPICS_QUERIES),
)


class StoricoDatiJob:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], router: Any, redis: Any, *,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC), check_s: float = CHECK_S) -> None:
        self._sm, self._router, self._redis, self._clock, self._check_s = sessionmaker, router, redis, clock, check_s
        self._last: dict[str, datetime] = {}  # without Redis

    # state ------------------------------------------------------------------------------------------------------

    async def _last_run(self, step: str) -> datetime | None:
        if self._redis is not None:
            try:
                raw = await self._redis.get(LAST_KEY + step)
                if raw:
                    return datetime.fromisoformat(_s(raw))
            except Exception:  # noqa: BLE001
                log.debug("storico dati: last run of %s unreadable", step)
        return self._last.get(step)

    async def _mark(self, step: str, now: datetime, result: dict) -> None:
        self._last[step] = now
        if self._redis is None:
            return
        try:
            await self._redis.set(LAST_KEY + step, now.isoformat(), ex=8 * 86400)
            raw = await self._redis.get(STATE_KEY)
            state = json.loads(_s(raw)) if raw else {}
            state[step] = {"at": now.isoformat(), **result}
            await self._redis.set(STATE_KEY, json.dumps(state, default=str), ex=8 * 86400)
        except Exception:  # noqa: BLE001
            log.debug("storico dati: state of %s not stored", step)

    async def _due(self, step: str, now: datetime, every: timedelta) -> bool:
        last = await self._last_run(step)
        return last is None or now - last >= every

    # steps ------------------------------------------------------------------------------------------------------

    async def _read(self, name: str, fn: Callable[[Any], Awaitable[Any]]) -> str:
        try:
            async with self._sm() as session, open_source(session, self._sm, self._redis, name) as src:
                await asyncio.wait_for(fn(src), READ_CAP_S)
            return "ok"
        except SMTError as e:
            return "spenta" if (e.details or {}).get("reason") in ("disabled", "not_configured") else e.message[:80]
        except TimeoutError:
            return "lento"
        except Exception as e:  # noqa: BLE001  one source never stops the others
            return type(e).__name__

    async def snapshot(self) -> dict:
        return {label: await self._read(name, fn) for label, name, fn in SNAPSHOT_READS}

    async def _priority_symbols(self) -> list[str]:
        """The titles of the real-money accounts, sorted, at most PRIORITY_MAX; empty without a database or when it
        cannot be read (the rotation goes on)."""
        if self._sm is None:
            return []
        from smtrading.newsllm.alerts import real_money_symbols

        try:
            async with self._sm() as session:
                return sorted(await real_money_symbols(session, self._redis))[:PRIORITY_MAX]
        except Exception:
            log.warning("storico dati: titles of the real-money accounts unreadable", exc_info=True)
            return []

    async def _symbols(self, skip: set[str] | None = None) -> list[str]:
        from smtrading.storico import backfill

        followed = sorted(set(await backfill.followed_symbols(self._redis)) - (skip or set()))
        if not followed:
            return []
        start = 0
        if self._redis is not None:
            try:
                start = int(_s(await self._redis.get(CURSOR_KEY) or 0))
            except Exception:  # noqa: BLE001
                start = 0
        start %= len(followed)
        chunk = (followed[start:] + followed[:start])[:NEWS_SYMBOLS]
        if self._redis is not None:
            try:
                await self._redis.set(CURSOR_KEY, str((start + NEWS_SYMBOLS) % len(followed)))
            except Exception:  # noqa: BLE001
                log.debug("storico dati: news cursor not stored")
        return chunk

    async def _read_news(self, symbols: list[str], out: dict[str, Any]) -> None:
        """Through the router (its cache, rate limits and provider quotas), one symbol at a time: a symbol the router
        refuses never stops the others."""
        for sym in symbols:
            try:
                out["notizie"] += len(await self._router.get_news([sym], NEWS_LIMIT))
                out["simboli"].append(sym)
            except Exception as e:  # noqa: BLE001
                log.debug("storico dati: news of %s not read (%s)", sym, type(e).__name__)

    async def news_real(self) -> dict:
        """The news of the titles of the real-money accounts, every PRIORITY_EVERY (review 15/12: through the
        rotation alone a held title was read less than once a day, its grave news too late for the sentinel)."""
        out: dict[str, Any] = {"simboli": [], "notizie": 0}
        await self._read_news(await self._priority_symbols(), out)
        return out

    async def news(self) -> dict:
        """The rotation: NEWS_SYMBOLS followed titles in turn, those of the real-money accounts left out (read by
        `news_real`), then the RSS feeds."""
        out: dict[str, Any] = {"simboli": [], "notizie": 0, "rss": None}
        await self._read_news(await self._symbols(set(await self._priority_symbols())), out)
        out["rss"] = await self._rss()
        return out

    async def _rss(self) -> str:
        """The RSS feeds of the rssnews connector (on, under its rate limit), kept as they are."""
        from smtrading.connectors.models import Connector
        from smtrading.datasources import gateway
        from smtrading.marketdata import quota, served
        from smtrading.marketdata.providers.rssnews import RssNewsProvider
        from smtrading.marketdata.ratelimit import acquire
        from smtrading.marketdata.types import Capability

        name = RssNewsProvider.name
        async with self._sm() as session:
            conn = await session.get(Connector, name)
        if conn is None or not conn.enabled:
            return "spenta"
        try:
            if not await acquire(self._redis, name, conn.rate_limit_per_min or RssNewsProvider.default_rate_limit_per_min):
                return "limite"
            await quota.count(self._redis, name, 1)
        except Exception:  # noqa: BLE001  Redis down: the read goes ahead
            log.debug("storico dati: rss rate limit unreadable")
        try:
            async with gateway.client_factory() as http:
                items = await asyncio.wait_for(RssNewsProvider({}, http).latest(), READ_CAP_S)
        except Exception as e:  # noqa: BLE001
            await served.record(self._redis, name, str(Capability.news), False)
            return type(e).__name__
        await served.record(self._redis, name, str(Capability.news), True)
        dati.keep_news(name, items)
        return "ok"

    async def world(self) -> dict:
        async def search(src: Any) -> Any:
            if await src.cooling_down():
                raise _Cooling
            return await src.search(WORLD_QUERY, 1, WORLD_LIMIT, "english")

        try:
            async with self._sm() as session, open_source(session, self._sm, self._redis, "gdelt") as src:
                got = await asyncio.wait_for(search(src), READ_CAP_S)
        except _Cooling:
            return {"esito": "in pausa (GDELT ha rifiutato di recente)"}
        except SMTError as e:
            return {"esito": e.message[:120]}
        except Exception as e:  # noqa: BLE001
            return {"esito": type(e).__name__}
        return {"esito": "ok", "articoli": len(got.get("articles") or [])}

    async def tick(self) -> dict:
        """The steps due now; {step: result}."""
        out: dict[str, Any] = {}
        if runtime.current() is None:  # no writer in this process: nothing would be kept
            return out
        now = self._clock()
        local = now.astimezone(ROME)
        steps: list[tuple[str, Callable[[], Awaitable[Any]]]] = []
        if NEWS_FROM <= local.time() < NEWS_TO:
            if await self._due("notizie reali", now, PRIORITY_EVERY):  # first: before the rotation
                steps.append(("notizie reali", self.news_real))
            if await self._due("notizie", now, NEWS_EVERY):
                steps.append(("notizie", self.news))
            if await self._due("mondo", now, GDELT_EVERY):
                steps.append(("mondo", self.world))
        if local.time() >= SNAPSHOT_AT:
            last = await self._last_run("istantanea")
            if last is None or last.astimezone(ROME).date() < local.date():
                steps.append(("istantanea", self.snapshot))
        if NIGHT_FROM <= local.time() < NIGHT_TO and await self._due("recupero", now, BACKFILL_EVERY):
            steps.append(("recupero", lambda: backfill_one(self._sm, self._redis)))
        for step, fn in steps:
            try:
                result = await fn()
            except Exception as e:
                log.warning("storico dati: %s failed", step, exc_info=True)
                result = {"esito": type(e).__name__}
            await self._mark(step, now, result if isinstance(result, dict) else {"esito": result})
            out[step] = result
        return out

    async def run(self) -> None:
        from smtrading.worker.jobstate import job_tick
        while True:
            try:
                await self.tick()
            except Exception:
                log.exception("storico dati failed")
            await job_tick()
            await asyncio.sleep(self._check_s)


class _Cooling(Exception):
    pass
