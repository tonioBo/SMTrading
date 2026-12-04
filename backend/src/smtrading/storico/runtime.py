"""The price history of this process: installed by the processes that route prices (api, worker, automatic rules),
off everywhere else (tests, command line) until `install`.

`offer_quote` and `offer_bars` are what the market-data router and the stream manager call: no I/O, never raise, a
no-op when not installed. `active()` tells the router it may read bars from the database. `SMT_STORICO_PREZZI=false`
keeps it off even when installed. The kept data of the news and the free data sources (`storico.dati`) go through
the same runtime (`current().dati`, fed by `storico.dati.keep_*`). Writer stats go to Redis every STATS_S for the services page (STATS_KEY, per
process)."""

import asyncio
import contextlib
import json
import logging
import os
from datetime import UTC, datetime
from typing import Any

from smtrading.common.config import get_settings
from smtrading.marketdata.types import Bar, Quote
from smtrading.storico.dati import DataWriter
from smtrading.storico.writer import BarWriter, TickWriter

log = logging.getLogger("smtrading.storico")

STATS_KEY = "storico:scrittura:"  # + process name
STATS_S = 60.0
STATS_TTL_S = 300


class Runtime:
    def __init__(self, sessionmaker: Any, redis: Any = None, process: str = "") -> None:
        self.sessionmaker, self.redis, self.process = sessionmaker, redis, process or f"pid{os.getpid()}"
        self.ticks = TickWriter(sessionmaker, redis=redis)
        self.bars = BarWriter(sessionmaker, redis=redis)
        self.dati = DataWriter(sessionmaker, redis=redis)  # news, macro, sentiment, predictions, events
        self._stats_task: asyncio.Task | None = None

    def stats(self) -> dict[str, Any]:
        return {"processo": self.process, "prezzi": self.ticks.stats(), "candele": self.bars.stats(),
                "dati": self.dati.stats(), "at": datetime.now(UTC).isoformat()}

    async def _publish(self) -> None:
        while True:
            await asyncio.sleep(STATS_S)
            if self.redis is None:
                continue
            try:
                await asyncio.wait_for(self.redis.set(STATS_KEY + self.process, json.dumps(self.stats()),
                                                      ex=STATS_TTL_S), 2.0)
            except Exception:  # noqa: BLE001
                log.debug("storico: writer stats not published")

    def start(self) -> None:
        with contextlib.suppress(RuntimeError):
            self._stats_task = asyncio.get_running_loop().create_task(self._publish())

    async def close(self) -> None:
        if self._stats_task is not None:
            self._stats_task.cancel()
            with contextlib.suppress(BaseException):
                await self._stats_task
        await self.ticks.close()
        await self.bars.close()
        await self.dati.close()


_rt: Runtime | None = None


def install(sessionmaker: Any, redis: Any = None, *, process: str = "", settings: Any = None) -> Runtime | None:
    """Turn the price history on for this process (None when SMT_STORICO_PREZZI is false)."""
    global _rt
    settings = settings or get_settings()
    if not getattr(settings, "storico_prezzi", True):
        log.info("storico prezzi: off (SMT_STORICO_PREZZI=false)")
        return None
    _rt = Runtime(sessionmaker, redis, process)
    _rt.start()
    return _rt


async def uninstall() -> None:
    global _rt
    rt, _rt = _rt, None
    if rt is not None:
        await rt.close()


def current() -> Runtime | None:
    return _rt


def active() -> bool:
    return _rt is not None


def offer_quote(q: Quote) -> None:
    rt = _rt
    if rt is not None:
        rt.ticks.offer(q)


def offer_bars(symbol: str, kind: str, provider: str, bars: list[Bar],
               covered: tuple[datetime, datetime] | None = None) -> None:
    rt = _rt
    if rt is not None:
        rt.bars.offer(symbol, kind, provider, bars, covered)
