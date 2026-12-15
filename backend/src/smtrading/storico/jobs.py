"""The worker's «storico prezzi» job: the upkeep of the price history.

Every CHECK_S:
- minute bars from the ticks (`ticks_to_bars`): the closed minutes since the last pass (at most CATCHUP minutes, from
  MINUTE_LAG ago) and the last DELAY_TAIL (the delayed providers' ticks, review 15/12), one bar per symbol and minute
  from the stored ticks (price: last, else the bid/ask midpoint; no volume; provider TICKS), where no bar exists yet
  or completing one of ours (the stream's and the providers' bars are kept);
- partitions (`partitions.ensure_partitions`), once per UTC day.

Every PASS_S, while the markets are closed (Rome time):
- from EVENING_FROM: the evening refresh of the daily bars of the whole catalog (`backfill.refresh_pass`), once per
  Rome day, carried on through the night until done;
- in the night window [NIGHT_FROM, NIGHT_TO), and all Saturday and Sunday: the backfill (`backfill.backfill_pass`).
Both share the pass's provider requests (the refresh first): CALLS_PER_PASS in the evening, NIGHT_CALLS_PER_PASS in
the night window and at weekends, every page counted, at most PACE_PER_MIN a minute (Alpaca allows 200) and no
longer than PASS_MAX_S (`storico.context`). Alpaca's US stock bars come from the feed `SMT_STORICO_FEED` (default
"sip", the consolidated feed: every exchange's volume; IEX again, with a warning, if the data plan refuses it), not
from the connector's "historical_feed" (which decides what the Sestante «barre1m» job sends). Nothing runs with
SMT_STORICO_PREZZI=false. Nothing here places or changes an order.

Sizing (03/12/2026, catalog of about 3,300 US, 1,400 European, 100 crypto, 28 forex; owner decision of 03/12): a night
pass is at most 300 requests, in practice about 150-250 (pages of about 1 MB take time), about 2,500 an hour:
about 17,000 in a weekday night, about 60,000 in a weekend day. The work: about 37,000 Alpaca pages for a year of
consolidated minutes of the US catalog (about 375 million bars), about 52,000 Binance pages for a year of crypto
minutes, about 3,000 for the 5 years of the followed symbols, about 7,000 Yahoo calls for the European month of
minutes, about 5,000 for the deeper daily history: about 105,000 requests, so three to four nights with a weekend.
Disk: about 70 GB more (about 140 bytes per minute bar with its index: 55 GB the US year, 8 GB crypto, 5 GB the
followed symbols' older years, 2 GB Europe; the daily bars of up to 40 years about 3 GB), in the monthly partitions
of bars_1m."""

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.common.config import get_settings
from smtrading.storico import backfill, context, partitions
from smtrading.storico.store import TICKS
from smtrading.storico.writer import count_rows

log = logging.getLogger("smtrading.storico")

ROME = ZoneInfo("Europe/Rome")
CHECK_S = 60
PASS_S = 300
CALLS_PER_PASS = 60
NIGHT_CALLS_PER_PASS = 300  # in the night window and at weekends (owner decision of 03/12/2026)
PACE_PER_MIN = 150  # Alpaca: 200 a minute, the rest for the live requests
PASS_MAX_S = 240
EVENING_FROM = time(22, 30)
NIGHT_FROM, NIGHT_TO = time(0, 30), time(7, 30)
MINUTE_LAG = timedelta(minutes=2)
CATCHUP = timedelta(minutes=60)
# review 15/12: Yahoo's ticks carry `regularMarketTime`, about 15 minutes back, and reach `price_ticks` after the cursor
# passed their minute (SAN.MC: 1,072 ticks and no bar on 14/12). Every pass also reads the last DELAY_TAIL.
DELAY_TAIL = timedelta(minutes=30)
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
ON CONFLICT (symbol, ts) DO UPDATE
SET open = EXCLUDED.open, high = EXCLUDED.high, low = EXCLUDED.low, close = EXCLUDED.close
WHERE bars_1m.provider = '{TICKS}'
  AND (bars_1m.open, bars_1m.high, bars_1m.low, bars_1m.close)
      IS DISTINCT FROM (EXCLUDED.open, EXCLUDED.high, EXCLUDED.low, EXCLUDED.close)
"""


def _minute(t: datetime) -> datetime:
    return t.astimezone(UTC).replace(second=0, microsecond=0)


def _s(v: Any) -> str:
    return v.decode() if isinstance(v, bytes) else str(v)


async def ticks_to_bars(sessionmaker: async_sessionmaker[AsyncSession], redis: Any, now: datetime) -> int:
    """The minute bars of the closed minutes since the last pass, from the ticks, plus those of the last DELAY_TAIL
    (the ticks of a delayed provider arrive after the cursor passed their minute): a minute without a bar gets one,
    a bar of ours (provider TICKS) is completed with the ticks that arrived since; another provider's bar is kept.
    Returns the bars written (new or changed)."""
    upto = _minute(now - MINUTE_LAG)
    raw = await redis.get(CURSOR_KEY) if redis is not None else None
    since = datetime.fromisoformat(_s(raw)) if raw else upto - timedelta(minutes=10)
    since = max(since, upto - CATCHUP)
    if since >= upto:
        return 0
    since = min(since, upto - DELAY_TAIL)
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
                 pass_s: float = PASS_S, calls: int = CALLS_PER_PASS, night_calls: int = NIGHT_CALLS_PER_PASS,
                 pace: int | None = PACE_PER_MIN, max_s: float | None = PASS_MAX_S, settings: Any = None) -> None:
        self._sm, self._router, self._redis, self._clock = sessionmaker, router, redis, clock
        self._check_s, self._pass_s, self._calls, self._night_calls = check_s, pass_s, calls, night_calls
        self._pace, self._max_s = pace, max_s
        self._settings = settings
        self._partitions_on: date | None = None
        self._last_pass: datetime | None = None

    def calls_for(self, local: datetime) -> int:
        """The requests of a pass: more in the night window and at weekends, the evening ones unchanged."""
        return self._night_calls if night(local) else self._calls

    def feed(self) -> str:
        try:
            value = str(getattr(self._settings or get_settings(), "storico_feed", context.SIP) or "").lower()
        except Exception:  # noqa: BLE001
            value = context.SIP
        return value if value in context.FEEDS else context.SIP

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
        calls = self.calls_for(local)
        ctx = context.HistoryContext(feed=self.feed(), per_min=self._pace, max_s=self._max_s)
        with context.use(ctx):
            if evening(local):
                day = refresh_day(local)
                await backfill.refresh_pass(self._sm, self._router, now, day, calls=calls,
                                            redis=self._redis, out=result)
                out["aggiornamento_serale"] = day.isoformat()
            if night(local) and result.calls < calls and not ctx.expired():
                await backfill.backfill_pass(self._sm, self._router, now, calls=calls, redis=self._redis,
                                             out=result)
                out["recupero"] = True
        if result.calls:
            out["passata"] = result.as_dict()
            out["chiamate_max"] = calls
            out["flusso"] = context.IEX if ctx.feed_refused else ctx.feed
            if ctx.feed_refused:
                out["flusso_nota"] = f"{ctx.feed} rifiutato da Alpaca, usato iex: {ctx.feed_refused}"[:300]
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
