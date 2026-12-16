"""The base of SMTrading's data sources (not market-data providers): free public sources
read for the agents' read-only MCP tools (`smtrading.mcp.tools_datasources`).

A data source is a connector like the market-data providers (a `connectors` row: on/off,
health, last error, rate limit, quota counters, the «Connettori» page) but it is not in
the router's priorities and has no price capability. Its requests go through `_get`, which
takes a token from the connector's rate limit (`admit`, set by the gateway), never puts the
URL in an error (FRED's key is a query parameter) and remembers the outcome, which the
gateway writes as the connector's health.

Errors: `SourceError` (the source did not answer or answered badly; the message is plain
Italian, safe to show), `NotConfigured` (a setting is missing, e.g. FRED's key).
Cache: `cache_json` in Redis under `ds:<source>:…`; Redis failures never block a read.
While `refreshing(margin_s)` is on (the worker's warm-up, `datasources.warm`), a cached
value with less than `margin_s` seconds left counts as missing, so it is read again
before it expires under the agents.

Concurrency: a snapshot made of many independent requests runs them together through
`gather_limited` (at most `CONCURRENCY` at a time; every request still takes its token from
the connector's rate limit and its spacing from `_pace`), so a cold read lasts about as
long as its slowest request, not their sum.
"""

import asyncio
import contextlib
import contextvars
import json
import logging
from collections.abc import Awaitable, Callable, Iterable, Iterator
from decimal import Decimal
from typing import Any, ClassVar

import httpx

from smtrading.instruments.models import AssetClass
from smtrading.neurograph import raccolta

log = logging.getLogger(__name__)

TIMEOUT_S = 15.0
CONCURRENCY = 4  # requests of one snapshot in flight together

# the warm-up's margin: a cached value with fewer seconds left counts as missing (0: off)
_refresh_below: contextvars.ContextVar[int] = contextvars.ContextVar("ds_refresh_below",
                                                                     default=0)


class SourceError(Exception):
    """The source did not answer or answered badly: a plain Italian message, no secrets.
    `status`: the HTTP status when the source answered with an error, else None."""

    def __init__(self, message: str = "", status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class NotConfigured(Exception):
    """The source needs a setting that is missing (e.g. FRED's key)."""


class DataSource:
    name: ClassVar[str] = ""
    label: ClassVar[str] = ""  # the display name (the «Fiume dei flussi», messages)
    description: ClassVar[str] = ""  # what it gives, in Italian (the «Connettori» page)
    # what it offers, in Italian words (the «Connettori» page shows them as capabilities)
    capabilities: ClassVar[frozenset[str]] = frozenset()
    asset_classes: ClassVar[frozenset[AssetClass]] = frozenset()
    requires_key: ClassVar[bool] = False
    config_fields: ClassVar[tuple[str, ...]] = ()
    optional_config_fields: ClassVar[tuple[str, ...]] = ()
    default_rate_limit_per_min: ClassVar[int] = 60
    default_hourly_budget: ClassVar[int | None] = None
    default_daily_budget: ClassVar[int | None] = None
    # the citation the source's terms require in every answer (None: none required)
    attribution: ClassVar[str | None] = None
    # the longest wait for one answer (a slow portal raises it: the tools cap their own wait
    # and let the read go on, so a longer one fills the cache instead of failing)
    timeout_s: ClassVar[float] = TIMEOUT_S

    def __init__(self, config: dict, http: httpx.AsyncClient, redis: Any = None,
                 admit: Callable[[], Awaitable[None]] | None = None) -> None:
        self.config = config
        self.http = http
        self.redis = redis
        self.admit = admit
        # (ok, error) of the requests that reached (or tried to reach) the source: the last
        # failure, else ok (requests read together finish in any order)
        self.outcome: tuple[bool, str | None] | None = None
        # outcomes of other connectors this source went through ({name: (ok, error)}: the local model's requests
        # through the bus, `smmesh`), recorded as their health by the gateway too
        self.other_outcomes: dict[str, tuple[bool, str | None]] = {}

    @classmethod
    def settings_config(cls, settings) -> dict:
        """What the source takes from the settings (`.env`), merged into its config when
        built by the gateway: never stored, never shown."""
        return {}

    @classmethod
    async def session_config(cls, session) -> dict:
        """What the source takes from other settings in the database when prepared (`gateway.prepare_source`),
        merged into its config: never stored in its own row, never shown (the local model: the bus, `smmesh`)."""
        return {}

    def headers(self) -> dict[str, str]:
        return {}

    async def _pace(self) -> None:
        """Wait before a request when the source's terms ask for spacing (SEC EDGAR)."""

    async def _get(self, url: str, *, params: dict | None = None,
                   allow: tuple[int, ...] = ()) -> httpx.Response:
        """A GET counted against the connector's rate limit; a status in `allow` (e.g. 404:
        «no such data») is an answer, not a failure."""
        if self.admit is not None:
            await self.admit()
        await self._pace()
        try:
            r = await self.http.get(url, params=params, headers=self.headers(),
                                    timeout=self.timeout_s)
        except httpx.HTTPError as e:  # never the URL: it may carry a key
            self.outcome = (False, f"{type(e).__name__}")
            raise SourceError(f"{self.label} non risponde ({type(e).__name__})") from None
        if r.status_code >= 400 and r.status_code not in allow:
            self.outcome = (False, f"HTTP {r.status_code}")
            raise SourceError(f"{self.label} ha risposto con un errore (HTTP {r.status_code})",
                              r.status_code)
        if self.outcome is None or self.outcome[0]:  # a failure of the same read stands
            self.outcome = (True, None)
        if r.status_code < 400:  # a copy for Sestante («raccolta», off by default):
            # a background task; secret query parameters dropped, headers never read
            raccolta.tee_source_soon(self.redis, self.name, url, params, r)
        return r

    async def _json(self, url: str, *, params: dict | None = None,
                    allow: tuple[int, ...] = ()) -> Any:
        """The JSON body; None for a status in `allow`."""
        r = await self._get(url, params=params, allow=allow)
        if r.status_code in allow:
            return None
        try:
            return r.json()
        except ValueError:
            self.outcome = (False, "risposta non leggibile")
            raise SourceError(f"{self.label} ha risposto in un formato inatteso") from None

    def unexpected(self, what: str) -> SourceError:
        self.outcome = (False, f"formato inatteso: {what}")
        return SourceError(f"{self.label} ha risposto in un formato inatteso ({what})")

    async def health_check(self) -> None:
        raise NotImplementedError


DATA_SOURCES: dict[str, type[DataSource]] = {}


def register[T: type[DataSource]](cls: T) -> T:
    DATA_SOURCES[cls.name] = cls
    return cls


def _s(v: Any) -> str:
    return v.decode() if isinstance(v, bytes) else v


@contextlib.contextmanager
def refreshing(margin_s: int) -> Iterator[None]:
    """Within it, cached values with less than `margin_s` seconds left are read again (the
    warm-up); the tasks started inside inherit it."""
    token = _refresh_below.set(margin_s)
    try:
        yield
    finally:
        _refresh_below.reset(token)


async def _expiring(redis: Any, key: str) -> bool:
    margin = _refresh_below.get()
    if not margin:
        return False
    try:
        left = await redis.ttl(key)
    except Exception:  # noqa: BLE001 - no TTL readable: the copy stands
        return False
    return isinstance(left, int) and 0 <= left < margin


async def cache_read(redis: Any, key: str) -> Any:
    if redis is None:
        return None
    try:
        if await _expiring(redis, key):
            return None
        raw = await redis.get(key)
    except Exception:
        log.warning("data source cache read failed for %s", key, exc_info=True)
        return None
    if raw is None:
        return None
    try:
        return json.loads(_s(raw))
    except ValueError:
        return None


async def cache_write(redis: Any, key: str, value: Any, ttl_s: int) -> None:
    if redis is None:
        return
    try:
        await redis.set(key, json.dumps(value, separators=(",", ":")), ex=ttl_s)
    except Exception:
        log.warning("data source cache write failed for %s", key, exc_info=True)


async def cache_json(redis: Any, key: str, ttl_s: int,
                     load: Callable[[], Awaitable[Any]]) -> Any:
    """The cached value of `key`, else `load()` stored for `ttl_s` seconds."""
    hit = await cache_read(redis, key)
    if hit is not None:
        return hit
    value = await load()
    await cache_write(redis, key, value, ttl_s)
    return value


async def gather_limited[T, R](items: Iterable[T], fn: Callable[[T], Awaitable[R]],
                               limit: int = CONCURRENCY) -> list[R | BaseException]:
    """`fn(item)` for every item, at most `limit` at a time, results (or the exception each
    raised) in the items' order. Never leaves a request running behind it."""
    sem = asyncio.Semaphore(limit)

    async def one(x: T) -> R:
        async with sem:
            return await fn(x)

    return await asyncio.gather(*(one(x) for x in items), return_exceptions=True)


def first_error(results: list, keep: tuple[type[BaseException], ...] = ()) -> None:
    """Raise the first exception of `results` that is not one of `keep` (those the caller
    turns into a missing series)."""
    for r in results:
        if isinstance(r, BaseException) and not isinstance(r, keep):
            raise r


def _q(d: Decimal, places: int | None) -> Decimal:
    return d if places is None else d.quantize(Decimal(1).scaleb(-places))


def _plain(d: Decimal | None) -> str | None:
    if d is None:
        return None
    s = format(d, "f")
    return "0" if s in ("-0", "") else s


def series_item(sid: str, name: str, unit: str, frequency: str,
                obs: list[tuple[str, Decimal]], places: int | None = None) -> dict:
    """One macro series as the agents read it: the latest value and date, the previous
    one and the change (value − previous), numbers as strings. `obs` newest first."""
    latest = obs[0] if obs else None
    prev = obs[1] if len(obs) > 1 else None
    value = _q(latest[1], places) if latest else None
    before = _q(prev[1], places) if prev else None
    return {"id": sid, "name": name, "unit": unit, "frequency": frequency,
            "value": _plain(value), "date": latest[0] if latest else None,
            "previous": _plain(before), "previous_date": prev[0] if prev else None,
            "change": _plain(value - before) if value is not None and before is not None
            else None}
