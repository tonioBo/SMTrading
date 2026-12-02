"""The worker's «storico prezzi» job: the upkeep of the price history.

Every CHECK_S:
- minute bars from the ticks (`ticks_to_bars`): the closed minutes since the last pass (at most CATCHUP minutes, from
  MINUTE_LAG ago), one bar per symbol and minute from the stored ticks (price: last, else the bid/ask midpoint; no
  volume; provider TICKS), where no bar exists yet (the stream's and the providers' bars are kept);
- partitions (`partitions.ensure_partitions`), once per UTC day.

Every PASS_S, while the markets are closed (Rome time):
- from EVENING_FROM: the evening refresh of the daily bars of the whole catalog (`backfill.refresh_pass`), once per
  Rome day, carried on through the night until done;
- in the night window [NIGHT_FROM, NIGHT_TO), and all Saturday and Sunday: the backfill (`backfill.backfill_pass`).
Both share CALLS_PER_PASS provider calls per pass (the refresh first). Nothing runs with SMT_STORICO_PREZZI=false.
Nothing here places or changes an order.

Sizing with the enlarged catalog (02/12/2026, about 3,300 US, 1,400 European, 100 crypto, 28 forex): a pass is at
most 60 calls, 720 an hour. The evening refresh needs about 1,600 (US in 17 requests of 200 symbols, Europe one
by one on Yahoo, under its 50% share of 2,000 an hour, crypto on Binance): about 2 h 15 from 22:30. The 10-year
daily backfill needs about 1,700 (US in about 170 requests of 20 symbols) in the 7 hours of a weekday night (about
5,000 calls, less the refresh): one night, two at most; the minute history then only for the symbols the stream
follows (about 40 today, 53 weekly chunks each: one more night)."""

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.common.config import get_settings
from smtrading.storico import backfill, partitions
from smtrading.storico.store import TICKS
from smtrading.storico.writer import count_rows

log = logging.getLogger("smtrading.storico")

ROME = ZoneInfo("Europe/Rome")
CHECK_S = 60
PASS_S = 300
CALLS_PER_PASS = 60
EVENING_FROM = time(22, 30)
NIGHT_FROM, NIGHT_TO = time(0, 30), time(7, 30)
MINUTE_LAG = timedelta(minutes=2)
CATCHUP = timedelta(minutes=60)
CURSOR_KEY = "storico:ticks1m:cursor"
STATE_KEY = "storico:lavoro"  # JSON: the last passes, for the services page

_TICKS_TO_BARS = f"""
INSERT INTO bars_1m (symbol, ts, open, high, low, close, volume, provider)
SELECT symbol, m, (array_agg(px ORDER BY ts))[1], max(px), min(px), (array_agg(px ORDER BY ts DESC))[1], NULL,
       '{TICKS}'
FROM (SELECT symbol, ts, date_trunc('minute', ts) AS m, COALESCE(last, (bid + ask) / 2) AS px
      FROM price_ticks WHERE ts >= :a AND ts < :b) t
WHERE px IS NOT NULL
GROUP BY symbol, m
ON CONFLICT (symbol, ts) DO NOTHING
"""


def _minute(t: datetime) -> datetime:
    return t.astimezone(UTC).replace(second=0, microsecond=0)


def _s(v: Any) -> str:
    return v.decode() if isinstance(v, bytes) else str(v)


async def ticks_to_bars(sessionmaker: async_sessionmaker[AsyncSession], redis: Any, now: datetime) -> int:
    """The minute bars of the closed minutes since the last pass, from the ticks. Returns the bars written."""
    upto = _minute(now - MINUTE_LAG)
    raw = await redis.get(CURSOR_KEY) if redis is not None else None
    since = datetime.fromisoformat(_s(raw)) if raw else upto - timedelta(minutes=10)
    since = max(since, upto - CATCHUP)
    if since >= upto:
        return 0
    async with sessionmaker() as session:
        result = await session.execute(text(_TICKS_TO_BARS), {"a": since, "b": upto})
        await session.commit()
    n = int(getattr(result, "rowcount", 0) or 0)
    if redis is not None:
        await redis.set(CURSOR_KEY, upto.isoformat())
    await count_rows(redis, "1m", n)
    return n


def evening(local: datetime) -> bool:
    return local.time() >= EVENING_FROM or local.time() < NIGHT_TO


def night(local: datetime) -> bool:
    return local.weekday() >= 5 or NIGHT_FROM <= local.time() < NIGHT_TO


def refresh_day(local: datetime) -> date:
    """The Rome day whose evening refresh is due: before NIGHT_TO it is still yesterday's evening."""
    return local.date() - timedelta(days=1) if local.time() < NIGHT_TO else local.date()


class StoricoJob:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], router: Any, redis: Any, *,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC), check_s: float = CHECK_S,
                 pass_s: float = PASS_S, calls: int = CALLS_PER_PASS, settings: Any = None) -> None:
        self._sm, self._router, self._redis, self._clock = sessionmaker, router, redis, clock
        self._check_s, self._pass_s, self._calls = check_s, pass_s, calls
        self._settings = settings
        self._partitions_on: date | None = None
        self._last_pass: datetime | None = None

    def enabled(self) -> bool:
        try:
            settings = self._settings or get_settings()
        except Exception:  # no configuration: nothing to keep up
            log.warning("storico: settings unreadable, job idle", exc_info=True)
            return False
        return bool(getattr(settings, "storico_prezzi", True))

    async def tick(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if not self.enabled():
            return out
        now = self._clock()
        try:
            out["barre_dai_prezzi"] = await ticks_to_bars(self._sm, self._redis, now)
        except Exception:
            log.warning("storico: minute bars from ticks failed", exc_info=True)
        if self._partitions_on != now.date():
            try:
                async with self._sm() as session:
                    out["partizioni"] = await partitions.ensure_partitions(session, now)
                    await session.commit()
                self._partitions_on = now.date()
            except Exception:
                log.warning("storico: partitions not checked", exc_info=True)
        if self._last_pass is None or now - self._last_pass >= timedelta(seconds=self._pass_s):
            self._last_pass = now
            try:
                out.update(await self.night_pass(now))
            except Exception:
                log.exception("storico: pass failed")
        return out

    async def night_pass(self, now: datetime) -> dict[str, Any]:
        local = now.astimezone(ROME)
        out: dict[str, Any] = {}
        result = backfill.PassResult()
        if evening(local):
            day = refresh_day(local)
            await backfill.refresh_pass(self._sm, self._router, now, day, calls=self._calls,
                                        redis=self._redis, out=result)
            out["aggiornamento_serale"] = day.isoformat()
        if night(local) and result.calls < self._calls:
            await backfill.backfill_pass(self._sm, self._router, now, calls=self._calls, redis=self._redis,
                                         out=result)
            out["recupero"] = True
        if result.calls:
            out["passata"] = result.as_dict()
            log.info("storico pass: %s", out)
            await self._remember(now, out)
        return out

    async def _remember(self, now: datetime, out: dict[str, Any]) -> None:
        import json
        try:
            await self._redis.set(STATE_KEY, json.dumps({"at": now.isoformat(), **out}, default=str))
        except Exception:  # noqa: BLE001
            log.debug("storico: pass state not stored")

    async def run(self) -> None:
        from smtrading.worker.jobstate import job_tick
        while True:
            await self.tick()
            await job_tick()  # «Salute del sistema»: last pass
            await asyncio.sleep(self._check_s)
