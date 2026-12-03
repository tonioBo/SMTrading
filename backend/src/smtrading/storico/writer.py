"""The writers of the price history: what the price path hands over is kept in memory and written in batches by a
background task, never on the caller's time.

`TickWriter.offer(quote)`: no I/O, never raises. A quote marked `suspect`, or equal to the previous one of its symbol
(same bid, ask and last), is not kept. The queue holds at most `max_queue` rows: when full the oldest row is dropped
and counted (`dropped`), with a warning at most every WARN_EVERY_S. Every `flush_s` the task writes the queue in
blocks of `batch` rows, one `INSERT … SELECT unnest(…) ON CONFLICT DO NOTHING` each (several processes may receive the
same quote); a block that fails is dropped and counted (`errors`), never retried, so a slow database cannot pile up a
backlog. The task ends when the queue is empty and the next offer starts it again.

`BarWriter.offer(symbol, kind, provider, bars, covered)`: the same for bars (the router's provider answers and the
stream's minute bars), each item with the coverage it brings; one transaction per flush.

Rows written per UTC day are counted in Redis (`DAY_KEY` + date: hash ticks, 1m, 1d) for the services page; every
flush that wrote something, failed or follows dropped rows counts on the «Fiume dei flussi» (`record_flush`)."""

import asyncio
import contextlib
import logging
import time
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text

from smtrading.flow import pulses
from smtrading.marketdata.types import Bar, Quote
from smtrading.storico import store

log = logging.getLogger("smtrading.storico")

FLUSH_S = 3.0
MAX_QUEUE = 200_000
BATCH = 5_000
MAX_BAR_ITEMS = 2_000
WARN_EVERY_S = 300.0
DAY_KEY = "storico:righe:"
DAY_KEY_TTL_S = 8 * 86400
REDIS_TIMEOUT_S = 2.0

_INSERT_TICKS = """
INSERT INTO price_ticks (symbol, ts, bid, ask, last, provider)
SELECT * FROM unnest(CAST(:symbol AS varchar[]), CAST(:ts AS timestamptz[]), CAST(:bid AS numeric[]),
                     CAST(:ask AS numeric[]), CAST(:last AS numeric[]), CAST(:provider AS varchar[]))
ON CONFLICT (symbol, ts) DO NOTHING
"""


class _Warn:
    def __init__(self) -> None:
        self._at = 0.0

    def __call__(self, msg: str, *args: Any) -> None:
        now = time.monotonic()
        if now - self._at >= WARN_EVERY_S:
            self._at = now
            log.warning(msg, *args)
        else:
            log.debug(msg, *args)


async def count_rows(redis: Any, what: str, n: int, now: datetime | None = None) -> None:
    if redis is None or n <= 0:
        return
    key = DAY_KEY + (now or datetime.now(UTC)).date().isoformat()
    try:
        await asyncio.wait_for(redis.hincrby(key, what, n), REDIS_TIMEOUT_S)
        await asyncio.wait_for(redis.expire(key, DAY_KEY_TTL_S), REDIS_TIMEOUT_S)
    except Exception:  # noqa: BLE001  a counter only
        log.debug("storico: row counter not updated")





async def record_flush(redis: Any, *, ticks: int = 0, bars: int = 0, ok: bool = True) -> None:
    """One flush on the river: the rows it wrote, and whether it failed or follows dropped rows. Nothing written
    and nothing lost: not counted."""
    if redis is None or (ok and ticks <= 0 and bars <= 0):
        return
    await pulses.add(redis, pulses.STORICO_W, "flush", ok=ok)
    if ticks > 0:
        await pulses.add(redis, pulses.STORICO_W, "prezzi", ok=ok, n=ticks)
    if bars > 0:
        await pulses.add(redis, pulses.STORICO_W, "candele", ok=ok, n=bars)


class _Background:
    """A flush task started on demand; it ends when there is nothing left."""

    def __init__(self, flush_s: float) -> None:
        self.flush_s = flush_s
        self._task: asyncio.Task | None = None
        self._lock = asyncio.Lock()  # held by a flush: never cancelled with rows in hand

    def pending(self) -> bool:
        raise NotImplementedError

    async def flush(self) -> int:
        async with self._lock:
            return await self._flush()

    async def _flush(self) -> int:
        raise NotImplementedError

    async def drain(self) -> int:
        """Wait for a flush in progress, then write what is left."""
        return await self.flush()

    def _kick(self) -> None:
        if self._task is not None and not self._task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # no loop (a sync caller): written at the next offer inside one
            return
        self._task = loop.create_task(self._run())

    async def _run(self) -> None:
        while True:
            await asyncio.sleep(self.flush_s)
            try:
                await self.flush()
            except Exception:
                log.exception("storico: flush failed")
            if not self.pending():
                return

    async def close(self) -> None:
        """Write what is left and stop the task."""
        task, self._task = self._task, None
        if task is not None and not task.done():
            async with self._lock:  # not in the middle of a flush
                task.cancel()
            with contextlib.suppress(BaseException):  # cancelled
                await task
        try:
            await self.flush()
        except Exception:
            log.exception("storico: last flush failed")


class TickWriter(_Background):
    def __init__(self, sessionmaker: Callable[[], Any], *, redis: Any = None, max_queue: int = MAX_QUEUE,
                 flush_s: float = FLUSH_S, batch: int = BATCH) -> None:
        super().__init__(flush_s)
        self._sm, self._redis, self._max, self._batch = sessionmaker, redis, max_queue, batch
        self._q: deque[tuple] = deque()
        self._last: dict[str, tuple] = {}
        self.kept = self.deduped = self.dropped = self.written = self.errors = 0
        self._dropped_seen = 0  # `dropped` at the last flush (a pulse on the river says rows were lost)
        self._warn = _Warn()

    def pending(self) -> bool:
        return bool(self._q)

    def queued(self) -> int:
        return len(self._q)

    def offer(self, q: Quote) -> None:
        try:
            if q.suspect is not None or (q.bid is None and q.ask is None and q.last is None):
                return
            prices = (q.bid, q.ask, q.last)
            if self._last.get(q.symbol) == prices:
                self.deduped += 1
                return
            self._last[q.symbol] = prices
            if len(self._q) >= self._max:
                self._q.popleft()
                self.dropped += 1
                self._warn("storico: tick queue full (%s): oldest dropped, %s so far", self._max, self.dropped)
            self._q.append((q.symbol, q.ts, q.bid, q.ask, q.last, q.provider))
            self.kept += 1
            self._kick()
        except Exception:  # noqa: BLE001  never in the way of a price
            self.errors += 1
            self._warn("storico: tick of %s not kept", getattr(q, "symbol", "?"))

    async def _flush(self) -> int:
        total = failed = 0
        while self._q:
            n = min(len(self._q), self._batch)
            rows = [self._q.popleft() for _ in range(n)]
            try:
                async with self._sm() as session:
                    result = await session.execute(text(_INSERT_TICKS), {
                        "symbol": [r[0] for r in rows], "ts": [r[1] for r in rows], "bid": [r[2] for r in rows],
                        "ask": [r[3] for r in rows], "last": [r[4] for r in rows],
                        "provider": [r[5] for r in rows]})
                    await session.commit()
                written = int(getattr(result, "rowcount", 0) or 0)
            except Exception as e:  # noqa: BLE001  dropped, counted
                self.errors += 1
                failed += 1
                self._warn("storico: %s ticks not written (%s)", len(rows), type(e).__name__)
                continue
            self.written += written
            total += written
            await count_rows(self._redis, "ticks", written)
        dropped, self._dropped_seen = self.dropped - self._dropped_seen, self.dropped
        await record_flush(self._redis, ticks=total, ok=not failed and not dropped)
        return total

    def stats(self) -> dict[str, int]:
        return {"in_coda": len(self._q), "tenuti": self.kept, "uguali": self.deduped, "scartati": self.dropped,
                "scritti": self.written, "errori": self.errors}


class BarWriter(_Background):
    def __init__(self, sessionmaker: Callable[[], Any], *, redis: Any = None, max_items: int = MAX_BAR_ITEMS,
                 flush_s: float = FLUSH_S) -> None:
        super().__init__(flush_s)
        self._sm, self._redis, self._max = sessionmaker, redis, max_items
        self._q: deque[tuple] = deque()
        self.dropped = self.written = self.errors = 0
        self._dropped_seen = 0
        self._warn = _Warn()

    def pending(self) -> bool:
        return bool(self._q)

    def queued(self) -> int:
        return len(self._q)

    def offer(self, symbol: str, kind: str, provider: str, bars: list[Bar],
              covered: tuple[datetime, datetime] | None = None) -> None:
        try:
            if kind not in store.KINDS or (not bars and covered is None):
                return
            if len(self._q) >= self._max:
                self._q.popleft()
                self.dropped += 1
                self._warn("storico: bar queue full (%s): oldest dropped, %s so far", self._max, self.dropped)
            self._q.append((symbol, kind, provider, list(bars), covered))
            self._kick()
        except Exception:  # noqa: BLE001
            self.errors += 1
            self._warn("storico: bars of %s not kept", symbol)

    async def _flush(self) -> int:
        items = list(self._q)
        self._q.clear()
        if not items:
            return 0
        rows: dict[str, list[store.BarRow]] = {"1m": [], "1d": []}
        for symbol, kind, provider, bars, _ in items:
            rows[kind].extend(store.bar_rows(symbol, provider, bars))
        written = {"1m": 0, "1d": 0}
        try:
            async with self._sm() as session:
                for kind in store.KINDS:
                    written[kind] = await store.write_bars(session, kind, rows[kind])
                for symbol, kind, _, _, covered in items:
                    if covered is not None:
                        await store.add_coverage(session, symbol, kind, covered[0], covered[1])
                await session.commit()
        except Exception as e:  # noqa: BLE001  dropped, counted
            self.errors += 1
            self._warn("storico: %s bar answers not written (%s)", len(items), type(e).__name__)
            self._dropped_seen = self.dropped
            await record_flush(self._redis, ok=False)
            return 0
        for kind, n in written.items():
            await count_rows(self._redis, kind, n)
        self.written += sum(written.values())
        dropped, self._dropped_seen = self.dropped - self._dropped_seen, self.dropped
        await record_flush(self._redis, bars=sum(written.values()), ok=not dropped)
        return sum(written.values())

    def stats(self) -> dict[str, int]:
        return {"in_coda": len(self._q), "scartati": self.dropped, "scritti": self.written, "errori": self.errors}
