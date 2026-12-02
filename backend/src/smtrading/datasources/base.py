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
"""

import json
import logging
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any, ClassVar

import httpx

from smtrading.instruments.models import AssetClass
from smtrading.neurograph import raccolta

log = logging.getLogger(__name__)

TIMEOUT_S = 15.0


class SourceError(Exception):
    """The source did not answer or answered badly: a plain Italian message, no secrets."""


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

    def __init__(self, config: dict, http: httpx.AsyncClient, redis: Any = None,
                 admit: Callable[[], Awaitable[None]] | None = None) -> None:
        self.config = config
        self.http = http
        self.redis = redis
        self.admit = admit
        # (ok, error) of the last request that reached (or tried to reach) the source
        self.outcome: tuple[bool, str | None] | None = None

    @classmethod
    def settings_config(cls, settings) -> dict:
        """What the source takes from the settings (`.env`), merged into its config when
        built by the gateway: never stored, never shown."""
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
            r = await self.http.get(url, params=params, headers=self.headers(), timeout=TIMEOUT_S)
        except httpx.HTTPError as e:  # never the URL: it may carry a key
            self.outcome = (False, f"{type(e).__name__}")
            raise SourceError(f"{self.label} non risponde ({type(e).__name__})") from None
        if r.status_code >= 400 and r.status_code not in allow:
            self.outcome = (False, f"HTTP {r.status_code}")
            raise SourceError(f"{self.label} ha risposto con un errore (HTTP {r.status_code})")
        self.outcome = (True, None)
        if r.status_code < 400:  # a copy for Neurograph («raccolta», off by default):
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


async def cache_read(redis: Any, key: str) -> Any:
    if redis is None:
        return None
    try:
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
