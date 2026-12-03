"""The worker's «data source warm-up»: the caches of the agents' slow data-source tools
filled a few minutes before the agents read them, so a routine never meets a cold cache
(a cold `get_macro` took 27.6 s on 03/12/2026 and Paperclip's gateway dropped the agent's
whole MCP connection).

When (local time, `get_settings().tz`), Monday to Friday: `HOURLY_MINUTE` minutes past every
hour from `FIRST_HOUR` to `LAST_HOUR` (the hour on the hour minus 5 minutes, for 07:00 to
22:00), plus `EXTRA_TIMES` (before the 08:45 and 15:15 routines).

What: `WARM` — get_macro us and euro (FRED, ECB, Eurostat), this week's economic calendar
(ForexFactory, read at most once an hour by its own gate), get_sentiment (alternative.me,
CFTC, Cboe) and get_predictions on `TOPICS` (Polymarket, Kalshi when on). Each read goes
through the connector like a tool call (off: skipped; its rate limit and pacing; health
written) inside `refreshing(REFRESH_MARGIN_S)`: a cached value about to expire before the
next run is read again, a fresh one is left alone. One source after the other, each within
`READ_CAP_S`. One log line per run; nothing raises out of a run.
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.common.config import get_settings
from smtrading.common.errors import SMTError
from smtrading.datasources.base import refreshing
from smtrading.datasources.gateway import open_source
from smtrading.worker.jobstate import job_tick

log = logging.getLogger(__name__)

HOURLY_MINUTE = 55
FIRST_HOUR, LAST_HOUR = 6, 21  # 06:55 … 21:55: before 07:00 … 22:00
EXTRA_TIMES = ((8, 40), (15, 10))  # before the 08:45 and 15:15 routines
REFRESH_MARGIN_S = 25 * 60  # cached values expiring within this are read again
READ_CAP_S = 60.0
TOPICS = ("fed", "inflazione", "lavoro", "mercati")

# (label, connector, read)
Read = tuple[str, str, Callable[[Any], Awaitable[Any]]]
WARM: tuple[Read, ...] = (
    ("macro us", "fred", lambda s: s.snapshot()),
    ("macro euro BCE", "ecb", lambda s: s.snapshot()),
    ("macro euro Eurostat", "eurostat", lambda s: s.snapshot()),
    ("calendario", "forexfactory", lambda s: s.week()),
    ("fear & greed", "feargreed", lambda s: s.index(5)),
    ("posizioni CFTC", "cftc", lambda s: s.positions()),
    ("VIX", "cboe", lambda s: s.vix(5)),
    *((f"previsioni {t} Polymarket", "polymarket", lambda s, t=t: s.markets(t, 15))
      for t in TOPICS),
    *((f"previsioni {t} Kalshi", "kalshi", lambda s, t=t: s.markets(t, 15)) for t in TOPICS),
)


def run_times(day: datetime) -> list[datetime]:
    """The day's run times (aware, in `day`'s zone), sorted; none on Saturday and Sunday."""
    if day.weekday() >= 5:
        return []
    base = day.replace(hour=0, minute=0, second=0, microsecond=0)
    hm = {(h, HOURLY_MINUTE) for h in range(FIRST_HOUR, LAST_HOUR + 1)} | set(EXTRA_TIMES)
    return sorted(base.replace(hour=h, minute=m) for h, m in hm)


def next_run(now: datetime) -> datetime:
    """The first run time strictly after `now` (aware, local zone)."""
    for i in range(8):
        day = now + timedelta(days=i)
        for t in run_times(day):
            if t > now:
                return t
    raise RuntimeError("no run time in a week")  # pragma: no cover - weekdays exist


class DataSourceWarmer:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], redis: Any,
                 clock: Callable[[], datetime] | None = None, tz: str | None = None) -> None:
        self.sessionmaker = sessionmaker
        self.redis = redis
        self.tz = ZoneInfo(tz or get_settings().tz)
        self.clock = clock or (lambda: datetime.now(self.tz))

    async def _one(self, name: str, fn: Callable[[Any], Awaitable[Any]]) -> str:
        """ok | off | the short error."""
        try:
            async with self.sessionmaker() as session, \
                    open_source(session, self.sessionmaker, self.redis, name) as src:
                await asyncio.wait_for(fn(src), READ_CAP_S)
            return "ok"
        except SMTError as e:
            return "off" if (e.details or {}).get("reason") in ("disabled", "not_configured") \
                else e.message[:80]
        except TimeoutError:
            return "lento"
        except Exception as e:  # noqa: BLE001 - one source never stops the others
            return type(e).__name__

    async def warm_once(self) -> dict[str, str]:
        """Every read of `WARM`; {label: ok | off | error}. Never raises."""
        start = time.monotonic()
        out: dict[str, str] = {}
        with refreshing(REFRESH_MARGIN_S):
            for label, name, fn in WARM:
                out[label] = await self._one(name, fn)
        ok = sum(v == "ok" for v in out.values())
        off = sum(v == "off" for v in out.values())
        failed = {k: v for k, v in out.items() if v not in ("ok", "off")}
        log.info("data source warm-up: %d ok, %d off, %d failed%s in %.1fs", ok, off,
                 len(failed), f" ({'; '.join(f'{k}: {v}' for k, v in failed.items())})"
                 if failed else "", time.monotonic() - start)
        return out

    async def run(self) -> None:
        while True:
            now = self.clock()
            await asyncio.sleep(max(0.0, (next_run(now) - now).total_seconds()))
            try:
                await self.warm_once()
                await job_tick()
            except Exception:
                log.warning("data source warm-up failed", exc_info=True)
