"""The context of a price-history pass (backfill, evening refresh), seen by the providers' history methods.

`use(ctx)` makes `ctx` the current one for the tasks of the pass (a ContextVar: nothing else sees it, e.g. the
Sestante «barre1m» job or a live request, which keep the Alpaca connector's own `historical_feed`):
- `feed`: the feed of Alpaca's stock bars for the price history (`SMT_STORICO_FEED`, default "sip": the
  consolidated feed, free for bars that end at least 15 minutes ago); `feed_refused` once Alpaca refused it
  (403/422): the rest of the pass uses IEX;
- `hit(provider)`: every HTTP request a provider makes for the pass (a page of Alpaca's bars, a page of Binance's
  klines), so the pass counts real requests (`take`) and not only router calls;
- `pace(n)`: at most `per_min` requests a minute (a sleep when over), and `expired()` after `max_s` seconds.

Nothing here imports the rest of SMTrading: providers may import it."""

import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

SIP, IEX = "sip", "iex"
FEEDS = (SIP, IEX)


@dataclass
class HistoryContext:
    feed: str | None = SIP
    per_min: int | None = None
    max_s: float | None = None
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    clock: Callable[[], float] = time.monotonic
    feed_refused: str | None = None  # why the feed was refused (the logged note)
    requests: dict[str, int] = field(default_factory=dict)
    _taken: dict[str, int] = field(default_factory=dict)
    _window: deque = field(default_factory=deque)
    _start: float | None = None

    def __post_init__(self) -> None:
        self._start = self.clock()

    def hit(self, provider: str, n: int = 1) -> None:
        self.requests[provider] = self.requests.get(provider, 0) + n

    def take(self) -> dict[str, int]:
        """The requests per provider since the last `take`."""
        out = {p: n - self._taken.get(p, 0) for p, n in self.requests.items() if n > self._taken.get(p, 0)}
        self._taken = dict(self.requests)
        return out

    def expired(self) -> bool:
        return self.max_s is not None and self._start is not None and self.clock() - self._start >= self.max_s

    async def pace(self, n: int) -> None:
        """Account `n` requests just made; sleep while more than `per_min` fall in the last minute."""
        if not self.per_min or n <= 0:
            return
        now = self.clock()
        self._window.append((now, n))
        while True:
            while self._window and now - self._window[0][0] >= 60:
                self._window.popleft()
            if sum(k for _, k in self._window) <= self.per_min or not self._window:
                return
            wait = 60 - (now - self._window[0][0])
            await self.sleep(max(wait, 0.05))
            now = self.clock()


_CTX: ContextVar[HistoryContext | None] = ContextVar("storico_history", default=None)


def current() -> HistoryContext | None:
    return _CTX.get()


@contextmanager
def use(ctx: HistoryContext | None) -> Iterator[HistoryContext | None]:
    token = _CTX.set(ctx)
    try:
        yield ctx
    finally:
        _CTX.reset(token)


def hit(provider: str, n: int = 1) -> None:
    """A provider's HTTP request (no-op outside a pass)."""
    ctx = _CTX.get()
    if ctx is not None:
        ctx.hit(provider, n)
