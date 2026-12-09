"""MarketDataRouter: the single entry point for market data.

Resolves the asset class of each symbol, reads the cache, then walks the providers in
priority order (skipping unregistered, disabled and rate-limited ones) with a timeout,
falling back on errors. Never lets a raw exception escape: callers always get SMTError.
"""

import asyncio
import functools
import hashlib
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

# Importing the providers package registers every built-in provider in PROVIDERS, so router
# users need no separate import. Providers depend only on provider/registry/types (never on
# the router), so this cannot cycle.
import smtrading.marketdata.providers  # noqa: F401
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.connectors.models import Connector
from smtrading.connectors.service import (
    get_connector_config,
    get_priorities,
    list_connectors,
    record_health,
)
from smtrading.flow import pulses
from smtrading.instruments.market_hours import market_status
from smtrading.instruments.models import BASE_ASSET_CLASSES, AssetClass, Instrument
from smtrading.instruments.service import canonical_symbol, get_instrument
from smtrading.marketdata import quality, quota, serialization, served
from smtrading.marketdata.bar_close import bar_is_closed, bars_cache_ttl
from smtrading.marketdata.cache import (
    CACHE_TTL,
    cache_get,
    cache_set,
    read_quote_meta,
    write_quote,
)
from smtrading.marketdata.news_relevance import mentions
from smtrading.marketdata.provider import DataProvider, ProviderUnsupported
from smtrading.marketdata.ratelimit import acquire
from smtrading.marketdata.registry import PROVIDERS
from smtrading.marketdata.types import (
    Bar,
    CalendarEvent,
    Capability,
    DayChange,
    ExtendedQuote,
    Fundamentals,
    InstrumentHit,
    NewsItem,
    Quote,
    ScreenFilter,
    Timeframe,
)
from smtrading.neurograph import raccolta
from smtrading.options.switch import options_switch
from smtrading.risk.settings import get_stale_threshold
from smtrading.storico import dati as storico_dati
from smtrading.storico import runtime as storico
from smtrading.storico import store as history_store

log = logging.getLogger(__name__)

PROVIDER_TIMEOUT_S = 10
BARS_MANY_TIMEOUT_S = 120  # history_bars_many: one request of many symbols, every page
QUOTE_TIMEOUT_PER_ITEM_S = 2  # batch quote calls: timeout grows with the batch size
# Calendar calls: timeout grows with the symbols of the group. Finnhub answers a group in one
# request, but Yahoo (the only calendar provider for eu_equity) makes up to 4 blocking calls
# per symbol (calendar, dividends, splits, plus fast_info when a dividend falls in range),
# typically 0.3-1 s each: 3 s a symbol covers even the one-at-a-time worst case, so 23 symbols
# get 69 s instead of the flat 10 s that cut the 06:00 corporate-actions job (07-08/12).
CALENDAR_TIMEOUT_PER_SYMBOL_S = 3
BARS_FLOOR_MAX = timedelta(hours=1)
# How late a provider's first bar may start, past the requested start, and still count as
# covering the range: 2 bar intervals, plus weekends/holidays for markets that close.
BARS_COVERAGE_INTERVALS = 2
BARS_CLOSED_MARKET_SLACK = timedelta(days=4)
INSTANCE_MAX_AGE_S = 60
RATE_LIMITED = "rate_limited"
DAY_CHANGE_TTL_S = 300  # «Mappa dei settori» / «Titoli più mossi»: 5 minutes per symbol
STALE_SETTINGS_TTL_S = 60  # the «quota vecchia» thresholds the quality guard counts with

_MISS = object()


@dataclass(frozen=True)
class _Instr:
    symbol: str
    asset_class: AssetClass
    provider_symbols: dict
    market: str | None = None  # the session rule of daily/weekly bars (bar_close)
    name: str | None = None  # the catalog name (news relevance)

    def override(self, provider: str) -> str | None:
        return self.provider_symbols.get(provider)


@dataclass(frozen=True)
class _Slot:
    name: str
    provider: DataProvider | None  # None: lacks the capability, or failed to build
    rate_limit: int
    build_error: str | None = None  # "Type: msg" when construction/config failed
    budget: quota.Budget | None = None  # hourly/daily allowance (marketdata.quota)
    capability: Capability | None = None  # what it is asked for (marketdata.served)
    exhausted: str | None = None  # daily allowance used up: never called (marketdata.quota)


# Asset classes served by polling only (no price stream): the poller refreshes them every
# streaming.OPEN_POLL_EVERY_S (shorter), so a cached quote this young counts as fresh for any caller
# that did not ask for an explicit refresh (max_age_s=0). Otherwise every short-max_age
# reader (the engine's order/stop checks, every ~1.5 s) refetches from Yahoo one symbol at a
# time and drains its 60-a-minute bucket.
POLL_ONLY_FRESH_S: dict[str, int] = {"eu_equity": 30}

# The share of a provider's per-minute bucket a background fetch (the price history's backfill and
# evening refresh: history_bars, history_bars_many) must leave for the others: the quotes of open
# markets keep their tokens (Yahoo: 15 of 60).
BACKGROUND_RESERVE = 0.25
# Since 08/12/2026 the quotes poller (poll_quotes) is a background caller too: the reserve goes
# to the on-demand reads (an order's price, the live risk checks of a real account, the agents).

# A provider priced per symbol (quote_batch_max 0: a request each) gets at most this many symbols
# per call: a polled chunk sized for a batch-priced provider (eToro 100, Alpaca 200) leaves its
# leftovers to the fallbacks, and one all-or-nothing batch of them could never fit their bucket.
PER_SYMBOL_QUOTE_BATCH = 5


@dataclass
class _Outcome:
    """Accumulates why providers failed, to pick the final error code."""

    errors: dict[str, str] = field(default_factory=dict)
    unsupported: bool = False
    attempted: bool = False  # at least one enabled, registered provider was considered

    def merge(self, other: "_Outcome") -> None:
        self.errors.update(other.errors)
        self.unsupported |= other.unsupported
        self.attempted |= other.attempted

    def error(self, capability: Capability, details: dict) -> SMTError:
        if not self.attempted:
            return SMTError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"no enabled provider for {capability}",
                {"errors": {}, "reason": "no_enabled_provider", **details},
            )
        if not self.errors and self.unsupported:
            return SMTError(
                ErrorCode.SYMBOL_NOT_FOUND, f"no provider supports this {capability}", details
            )
        return SMTError(
            ErrorCode.PROVIDER_UNAVAILABLE,
            f"no provider available for {capability}",
            {"errors": dict(self.errors), **details},
        )


_URL_QUERY = re.compile(r"(https?://[^\s?]+)\?\S*")
_SECRET_PARAM = re.compile(r"(?i)\b(token|apikey|api_key|key|secret)=[^&\s'\"]+")


def _redact(text: str) -> str:
    """Strip query strings from URLs and secret-looking query params: errors reach MCP agents and logs."""
    return _SECRET_PARAM.sub(r"\1=<redacted>", _URL_QUERY.sub(r"\1?<redacted>", text))


def _describe(e: BaseException) -> str:
    return _redact(f"{type(e).__name__}: {e}")


def _guard(fn):
    """Translate any unexpected exception (DB, Redis, bugs) into an SMTError."""

    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        try:
            return await fn(*args, **kwargs)
        except SMTError:
            raise
        except Exception as e:
            log.exception("market data router failure in %s", fn.__name__)
            raise SMTError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                "market data unavailable",
                {"error": f"{type(e).__name__}: {e}"},
            ) from e

    return wrapper


def _merge_errors(errors: list[SMTError]) -> SMTError | None:
    """One error for several failing groups: the first one's code and message, the missing
    symbols of all, each provider's error (prefixed by its asset class when they differ)."""
    if len(errors) <= 1:
        return errors[0] if errors else None
    symbols: list[str] = []
    merged: dict[str, str] = {}
    for e in errors:
        d = e.details or {}
        symbols.extend(d.get("symbols") or [])
        for name, why in (d.get("errors") or {}).items():
            merged[f"{d.get('asset_class')}:{name}"] = why
    first = errors[0]
    return SMTError(first.code, first.message, {"symbols": symbols, "errors": merged})


def _invalid(message: str, **details: Any) -> SMTError:
    return SMTError(ErrorCode.INVALID_ORDER, message, details or None)


def _cache_key(capability: Capability, args: dict) -> str:
    digest = hashlib.sha1(serialization.dumps(args).encode()).hexdigest()
    return f"md:{capability}:{digest}"


def _dumps_list(items: list) -> str:
    return serialization.dumps(items)


def _loads_list[T](cls: type[T]) -> Callable[[str], list[T]]:
    def load(s: str) -> list[T]:
        return [serialization.loads(json.dumps(x), cls) for x in json.loads(s)]

    return load


# Screener rows are free-form dicts: tag Decimal/datetime so they survive the cache.
def _encode_row_value(v: Any) -> Any:
    if isinstance(v, Decimal):
        return {"$dec": str(v)}
    if isinstance(v, datetime):
        return {"$dt": v.astimezone(UTC).isoformat()}
    if isinstance(v, date):
        return {"$date": v.isoformat()}
    if isinstance(v, dict):
        return {str(k): _encode_row_value(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_encode_row_value(x) for x in v]
    return v


def _decode_row_hook(d: dict) -> Any:
    if len(d) == 1:
        (k, v), = d.items()
        if k == "$dec":
            return Decimal(v)
        if k == "$dt":
            return datetime.fromisoformat(v)
        if k == "$date":
            return date.fromisoformat(v)
    return d


def _dumps_rows(rows: list[dict]) -> str:
    return json.dumps(_encode_row_value(rows), sort_keys=True)


def _loads_rows(s: str) -> list[dict]:
    return json.loads(s, object_hook=_decode_row_hook)


def _loads_extended(s: str) -> ExtendedQuote | None:
    return None if json.loads(s) is None else serialization.loads(s, ExtendedQuote)


def _utc(dt: datetime, name: str) -> datetime:
    if not isinstance(dt, datetime) or dt.tzinfo is None:
        raise _invalid(f"{name} must be a timezone-aware datetime")
    return dt.astimezone(UTC)


def _positive(value: int, name: str) -> None:
    if not isinstance(value, int) or value <= 0:
        raise _invalid(f"{name} must be a positive integer", **{name: value})


_TF_DURATION = {
    Timeframe.m1: timedelta(minutes=1),
    Timeframe.m5: timedelta(minutes=5),
    Timeframe.m15: timedelta(minutes=15),
    Timeframe.h1: timedelta(hours=1),
    Timeframe.d1: timedelta(days=1),
    Timeframe.w1: timedelta(weeks=1),
}


def _batch_timeout(items: int) -> float:
    return max(PROVIDER_TIMEOUT_S, QUOTE_TIMEOUT_PER_ITEM_S * items)


def _calendar_timeout(symbols: int) -> float:
    return max(PROVIDER_TIMEOUT_S, CALENDAR_TIMEOUT_PER_SYMBOL_S * symbols)


_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def _floor(dt: datetime, step: timedelta) -> datetime:
    """Floor a UTC datetime to a multiple of `step` since the epoch."""
    return dt - (dt - _EPOCH) % step


def _now() -> datetime:
    return datetime.now(UTC)


async def _closed_bars(
    provider: DataProvider, args: tuple, tf: Timeframe, market: str | None
) -> list[Bar]:
    """Drop still-forming candles; providers return raw bars. Closed = `bar_is_closed`:
    an exchange's 1d/1wk bar once its session has closed, otherwise ts + duration."""
    bars = await provider.get_bars(*args)
    now = _now()
    return [b for b in bars if bar_is_closed(market, tf, b.ts, now)]


# the price history (smtrading.storico) keeps these timeframes
STORED_KINDS = {Timeframe.m1: "1m", Timeframe.d1: "1d"}
# a provider's answer counts as final only this long after `now`: later bars may still be added or revised (Alpaca's
# recent minutes, a daily bar settled the next morning)
HISTORY_SETTLE = {"1m": timedelta(minutes=20), "1d": timedelta(days=3)}
# the tail asked of the providers starts this much before the end of the coverage (a daily bar stamped at another
# midnight, a minute late in the provider): the two parts are joined by bar
TAIL_OVERLAP = {Timeframe.m1: timedelta(minutes=0), Timeframe.d1: timedelta(days=1, hours=2)}


@dataclass(frozen=True)
class HistoryAnswer:
    symbol: str
    bars: list[Bar] | None
    provider: str | None
    complete: bool
    rank: datetime
    errors: dict[str, str] = field(default_factory=dict)
    unsupported: bool = False
    skipped: list[str] = field(default_factory=list)

    @property
    def rate_limited(self) -> bool:
        return bool(self.skipped) or any(v == RATE_LIMITED for v in self.errors.values())


def _keep_bars(symbol: str, kind: str, provider: str, bars: list[Bar], start: datetime, end: datetime,
               complete: bool) -> None:
    """Hand a fresh provider answer to the price history: always the bars; the coverage only for a complete
    answer, up to `now - HISTORY_SETTLE` (never raises)."""
    try:
        covered = None
        stop = min(end, _now() - HISTORY_SETTLE[kind])
        if complete and start < stop:
            covered = (start, stop)
        if bars or covered:
            storico.offer_bars(symbol, kind, provider, bars, covered)
    except Exception:
        log.debug("price history: bars of %s not kept", symbol, exc_info=True)


def _join_bars(kind: str, head: list[Bar], tail: list[Bar], start: datetime, end: datetime) -> list[Bar]:
    """The stored bars and the providers' tail, one bar per minute (1m) or per trading day (1d): the tail wins."""
    def key(b: Bar):
        return b.ts if kind == "1m" else history_store.day_of(b.ts)

    joined = {key(b): b for b in head}
    joined.update((key(b), b) for b in tail)
    return sorted((b for b in joined.values() if start <= b.ts < end), key=lambda b: b.ts)


def _bars_coverage(
    asset_class: AssetClass, tf: Timeframe, start: datetime, end: datetime
) -> Callable[[list[Bar]], tuple[bool, datetime]]:
    """(covers the range, rank) for a bars answer; a lower rank (earlier first bar) is wider.

    An empty answer starts "at end": it covers only a range shorter than the tolerance (a
    weekend for equities), so ranges with nothing in them do not trigger extra calls.
    """
    tolerance = BARS_COVERAGE_INTERVALS * _TF_DURATION[tf]
    if asset_class != AssetClass.crypto:
        tolerance += BARS_CLOSED_MARKET_SLACK

    def coverage(bars: list[Bar]) -> tuple[bool, datetime]:
        first = min((b.ts for b in bars), default=end)
        return first <= start + tolerance, first

    return coverage


class MarketDataRouter:
    def __init__(self, sessionmaker: async_sessionmaker, redis, http: httpx.AsyncClient):
        self._sm = sessionmaker
        self._redis = redis
        self._http = http
        self._instances: dict[str, tuple[DataProvider, float]] = {}
        self._inflight: dict[str, asyncio.Task] = {}
        self._clock = time.monotonic
        self.guard = quality.QuoteGuard(redis)
        self._stale_s: tuple[float, dict[str, int]] | None = None

    # ---------------------------------------------------------------- infrastructure

    async def _provider(self, session: AsyncSession, name: str, cls: type[DataProvider]):
        cached = self._instances.get(name)
        if (
            cached is not None
            and type(cached[0]) is cls
            and self._clock() - cached[1] < INSTANCE_MAX_AGE_S
        ):
            return cached[0]
        config = await get_connector_config(session, name)
        if cls.shares_credentials_with and not (config.get("key_id") and config.get("secret_key")):
            shared = await get_connector_config(session, cls.shares_credentials_with)
            config = {**config, "key_id": shared.get("key_id"),
                      "secret_key": shared.get("secret_key")}
        inst = cls(config, self._http)
        self._instances[name] = (inst, self._clock())
        return inst

    async def _slots(
        self, session: AsyncSession, asset_class: AssetClass, capability: Capability
    ) -> list[_Slot]:
        slots: list[_Slot] = []
        overrides: dict | None = None
        for name in await get_priorities(session, asset_class, capability):
            cls = PROVIDERS.get(name)
            if cls is None:
                continue
            conn = await session.get(Connector, name)
            if conn is None or not conn.enabled:
                continue
            # the options data: never called while the options system switch is off
            if asset_class == AssetClass.us_option and not (await options_switch(session)).on:
                continue
            rate = (
                conn.rate_limit_per_min
                if conn.rate_limit_per_min is not None
                else cls.default_rate_limit_per_min
            )
            if overrides is None:
                overrides = await quota.load_overrides(session)
            budget = quota.budget_of(cls, rate, overrides.get(name))
            if capability not in cls.capabilities:
                slots.append(_Slot(name, None, rate, budget=budget, capability=capability))
                continue
            try:
                provider = await self._provider(session, name, cls)
            except Exception as e:  # noqa: BLE001 - bad config/constructor: fall back
                slots.append(_Slot(name, None, rate, build_error=_describe(e), budget=budget,
                                   capability=capability))
                continue
            slots.append(_Slot(name, provider, rate, budget=budget, capability=capability))
        return await self._demote(slots)

    async def _demote(self, slots: list[_Slot]) -> list[_Slot]:
        """Providers near their hourly/daily budget, or that answered 429, go last
        (marketdata.quota): tried only when the others do not answer; so does one spending
        its daily budget ahead of the day's pace. A provider whose daily
        allowance is used up (or that answered 429 to it) is marked `exhausted` and is not
        called at all until the reset, even when it is the only one."""
        names = [s.name for s in slots if s.provider is not None and s.budget is not None]
        if not names:
            return slots
        try:
            used = await quota.usage(self._redis, names)
        except Exception:
            log.warning("quota usage unreadable; priorities unchanged", exc_info=True)
            return slots
        now = datetime.now(UTC)
        out: list[_Slot] = []
        demoted: set[str] = set()
        for s in slots:
            u = used.get(s.name) if s.name in names else None
            if u is None:
                out.append(s)
                continue
            gone = u.exhausted(s.budget)
            if gone is not None:
                until = u.blocked_until or quota.next_reset(quota.DAY, now)
                s = replace(s, exhausted=f"quota exhausted ({gone}) until {until.isoformat()}")
            if gone is not None or u.demoted(s.budget) is not None \
                    or quota.ahead_of_pace(u, s.budget, now):
                demoted.add(s.name)
            out.append(s)
        if not demoted or len(out) < 2:
            return out
        return [s for s in out if s.name not in demoted] + [s for s in out if s.name in demoted]

    def _flight_done(self, key: str, task: asyncio.Task) -> None:
        self._inflight.pop(key, None)
        if not task.cancelled():
            task.exception()  # mark retrieved even if every waiter was cancelled

    async def _single_flight(self, key: str, factory: Callable[[], Awaitable[Any]]) -> Any:
        """Concurrent identical requests share one in-flight task."""
        task = self._inflight.get(key)
        if task is None:
            task = asyncio.ensure_future(factory())
            self._inflight[key] = task
            task.add_done_callback(lambda t, key=key: self._flight_done(key, t))
        # shield: a cancelled waiter must not cancel the work other waiters share
        return await asyncio.shield(task)

    async def _plan(
        self, asset_class: AssetClass, capability: Capability
    ) -> list[_Slot]:
        async with self._sm() as session:
            return await self._slots(session, asset_class, capability)

    async def _resolve(self, symbols: list[str]) -> dict[str, _Instr]:
        out: dict[str, _Instr] = {}
        async with self._sm() as session:
            for raw in symbols:
                sym = canonical_symbol(raw)
                if sym in out:
                    continue
                inst = await get_instrument(session, sym)
                out[sym] = _Instr(sym, inst.asset_class, dict(inst.provider_symbols or {}),
                                  inst.market, inst.name)
        return out

    async def _cache_read(self, key: str) -> str | None:
        try:
            return await cache_get(self._redis, key)
        except Exception:
            log.warning("cache read failed for %s", key, exc_info=True)
            return None

    async def _cache_write(self, key: str, value: str, ttl: int) -> None:
        try:
            await cache_set(self._redis, key, value, ttl)
        except Exception:
            log.warning("cache write failed for %s", key, exc_info=True)

    def _tee(self, capability: Capability, provider: str, asset_class: AssetClass,
             key_args: dict, text: str) -> None:
        """A copy of a fresh provider result for Sestante («raccolta», off by default): a
        background task, never raises, never delays the call."""
        try:
            raccolta.tee_soon(self._redis, capability, provider, asset_class, key_args, text)
        except Exception:
            log.debug("raccolta tee failed", exc_info=True)

    async def _attempt(
        self,
        slot: _Slot,
        outcome: _Outcome,
        call: Callable[[DataProvider], Awaitable[Any]],
        memo: dict[str, Any] | None = None,
        batch: list | None = None,
        timeout: float | None = None,
        cost: Callable[[DataProvider, list], int] | None = None,
        background: bool = False,
    ) -> Any:
        """One provider call. Returns the result or _MISS (outcome annotated).

        `batch`, when given, is filled by `call` with the items it sends: the call then costs
        len(batch) rate-limit tokens (or `cost(provider, batch)`: a multi-symbol request is
        priced by its HTTP requests) and its timeout scales with the batch size. `timeout`
        replaces the default one (one token: history_bars_many's paged request). `background`:
        the call leaves BACKGROUND_RESERVE of the provider's bucket for the others.
        """
        outcome.attempted = True
        if slot.build_error is not None:
            outcome.errors[slot.name] = slot.build_error
            return _MISS
        if slot.provider is None:
            outcome.unsupported = True
            return _MISS
        if slot.exhausted is not None:  # no call: it would only be refused (and counted)
            outcome.errors[slot.name] = slot.exhausted
            return _MISS
        if memo is not None and slot.name in memo:
            result = memo[slot.name]
            if isinstance(result, ProviderUnsupported):
                outcome.unsupported = True
                return _MISS
            if isinstance(result, str):
                outcome.errors[slot.name] = result
                return _MISS
            return result[0]
        result = await self._attempt_uncached(slot, outcome, call, batch, timeout, cost, background)
        if memo is not None:
            if result is not _MISS:
                memo[slot.name] = (result,)
            elif slot.name in outcome.errors:
                memo[slot.name] = outcome.errors[slot.name]
            else:
                memo[slot.name] = ProviderUnsupported()
        return result

    async def _acquire(self, slot: _Slot, cost: int, *, background: bool = False) -> bool:
        """Rate-limit gate. A Redis failure fails open: the call proceeds. An admitted
        call is counted against the provider's quota (marketdata.quota). A background call
        leaves BACKGROUND_RESERVE of the bucket."""
        reserve = int(slot.rate_limit * BACKGROUND_RESERVE) if background else 0
        try:
            ok = await acquire(self._redis, slot.name, slot.rate_limit, cost=cost, reserve=reserve)
        except Exception:
            log.warning("rate limiter unavailable for %s; proceeding", slot.name, exc_info=True)
            return True
        if ok:
            await quota.count(self._redis, slot.name, min(max(int(cost), 1), slot.rate_limit))
        return ok

    async def _served(self, slot: _Slot, ok: bool) -> None:
        """A real call of the provider (the «Fiume dei flussi» pulse, marketdata.served)."""
        await served.record(self._redis, slot.name, str(slot.capability or ""), ok)

    async def _quota_error(self, slot: _Slot, exc: BaseException, text: str) -> None:
        """A 429: the provider is demoted for the rest of its period."""
        if quota.is_quota_error(exc, text):
            await quota.block(self._redis, slot.name,
                              slot.budget or quota.Budget(slot.rate_limit, None, None), text=text)

    async def _attempt_uncached(
        self,
        slot: _Slot,
        outcome: _Outcome,
        call: Callable[[DataProvider], Awaitable[Any]],
        batch: list | None,
        timeout: float | None = None,
        cost: Callable[[DataProvider, list], int] | None = None,
        background: bool = False,
    ) -> Any:
        assert slot.provider is not None
        coro = None
        try:
            coro = call(slot.provider)  # symbol mapping happens here (may be unsupported)
            size = len(batch) if batch else 1
            tokens = cost(slot.provider, batch) if cost is not None and batch else size
            if not await self._acquire(slot, tokens, background=background):
                outcome.errors[slot.name] = RATE_LIMITED
                return _MISS
            awaitable, coro = coro, None
            if timeout is None:
                timeout = PROVIDER_TIMEOUT_S if batch is None else _batch_timeout(size)
            try:
                result = await asyncio.wait_for(awaitable, timeout)
            except ProviderUnsupported:
                raise
            except Exception:
                await self._served(slot, False)
                raise
            await self._served(slot, True)
            return result
        except ProviderUnsupported:
            outcome.unsupported = True
            return _MISS
        except Exception as e:  # noqa: BLE001 - recorded, reported via PROVIDER_UNAVAILABLE
            outcome.errors[slot.name] = _describe(e)
            await self._quota_error(slot, e, outcome.errors[slot.name])
            return _MISS
        finally:
            if coro is not None and hasattr(coro, "close"):
                coro.close()

    async def _fetch(
        self,
        capability: Capability,
        asset_class: AssetClass,
        key_args: dict,
        ttl: int,
        call: Callable[[DataProvider], Awaitable[Any]],
        dumps: Callable[[Any], str],
        loads: Callable[[str], Any],
        outcome: _Outcome,
        memo: dict[str, Any] | None = None,
        coverage: Callable[[Any], tuple[bool, Any]] | None = None,
        timeout: float | None = None,
        background: bool = False,
        fresh: bool = False,
        served: dict[str, str] | None = None,
    ) -> Any:
        """Cache → providers in priority order → cache. Returns the result or _MISS.

        Identical concurrent fetches (same cache key) share one in-flight task; each caller
        merges the shared outcome into its own.

        `coverage`, when given, maps a result to (complete, rank): an incomplete result does
        not stop the walk; if no provider is complete, the lowest rank wins (ties: the earlier
        provider) and is what gets cached.

        `timeout`, when given, replaces each provider call's default one. `background`: each provider call leaves
        BACKGROUND_RESERVE of the provider's bucket for the others (the lab's nightly snapshot). `fresh`: the cache
        is not read (the answer is still cached). `served`, when given, gets "provider": the provider that answered,
        or "cache".
        """
        key = _cache_key(capability, {"asset_class": asset_class, **key_args})

        async def run() -> tuple[Any, _Outcome, str | None]:
            local = _Outcome()
            hit = None if fresh else await self._cache_read(key)
            if hit is not None:
                try:
                    return loads(hit), local, "cache"
                except Exception:
                    log.warning("cache entry %s undecodable", key, exc_info=True)
            best: Any = _MISS
            best_rank: Any = None
            best_slot = ""
            for slot in await self._plan(asset_class, capability):
                result = await self._attempt(slot, local, call, memo, timeout=timeout, background=background)
                if result is _MISS:
                    continue
                if coverage is not None:
                    complete, rank = coverage(result)
                    if not complete:
                        if best is _MISS or rank < best_rank:
                            best, best_rank, best_slot = result, rank, slot.name
                        continue
                text = dumps(result)
                await self._cache_write(key, text, ttl)
                self._tee(capability, slot.name, asset_class, key_args, text)
                return result, local, slot.name
            if best is not _MISS:
                text = dumps(best)
                await self._cache_write(key, text, ttl)
                self._tee(capability, best_slot, asset_class, key_args, text)
            return best, local, best_slot or None

        # a fresh read never shares the flight of a reader that accepts the cache
        result, shared, provider = await self._single_flight(key + ("|fresh" if fresh else ""), run)
        outcome.merge(shared)
        if served is not None and provider:
            served["provider"] = provider
        return result

    async def _fetch_one(
        self, capability: Capability, asset_class: AssetClass, key_args: dict, ttl: int,
        call, dumps, loads, details: dict,
        coverage: Callable[[Any], tuple[bool, Any]] | None = None,
        background: bool = False,
        fresh: bool = False,
        served: dict[str, str] | None = None,
    ) -> Any:
        outcome = _Outcome()
        result = await self._fetch(
            capability, asset_class, key_args, ttl, call, dumps, loads, outcome,
            coverage=coverage, background=background, fresh=fresh, served=served,
        )
        if result is _MISS:
            raise outcome.error(capability, details)
        return result

    @staticmethod
    def _by_class(instrs: dict[str, _Instr]) -> dict[AssetClass, list[_Instr]]:
        groups: dict[AssetClass, list[_Instr]] = {}
        for i in instrs.values():
            groups.setdefault(i.asset_class, []).append(i)
        return groups

    @staticmethod
    def _map_items(
        p: DataProvider, instrs: list[_Instr]
    ) -> list[tuple[str, str]]:
        """(canonical, provider symbol) for the symbols this provider can map."""
        items = []
        for i in instrs:
            try:
                items.append((i.symbol, p.map_symbol(i.symbol, i.asset_class, i.override(p.name))))
            except ProviderUnsupported:
                continue
        if not items:
            raise ProviderUnsupported(f"{p.name}: no mappable symbols")
        return items

    # ---------------------------------------------------------------- quotes

    @_guard
    async def get_quotes(self, symbols: list[str], *, max_age_s: int = 5) -> dict[str, Quote]:
        if not isinstance(max_age_s, int) or max_age_s < 0:
            raise _invalid("max_age_s must be a non-negative integer", max_age_s=max_age_s)
        if not symbols:
            return {}
        instrs = await self._resolve(symbols)
        key = f"quotes:{max_age_s}:" + ",".join(sorted(instrs))
        result = await self._single_flight(key, lambda: self._quotes(instrs, max_age_s))
        return {s: result[s] for s in instrs}

    @_guard
    async def poll_quotes(
        self, symbols: list[str]
    ) -> tuple[dict[str, Quote], SMTError | None]:
        """A fresh quote (max_age_s=0) of every symbol a provider served, and the error of
        the rest (None: all served; details `symbols`: the missing ones, `errors`: why each
        provider failed). A background call: it leaves BACKGROUND_RESERVE of each provider's
        bucket to the on-demand readers. Unlike get_quotes, a symbol no provider serves does
        not cost the others their quotes: the poller backs off only the missing ones (08/12/2026, 50 EU
        symbols were backed off together while Yahoo's bucket refused and the fallbacks
        missed a few). An unknown symbol still raises."""
        if not symbols:
            return {}, None
        instrs = await self._resolve(symbols)
        key = "pollquotes:" + ",".join(sorted(instrs))
        failures: list[SMTError] = []

        async def run() -> tuple[dict[str, Quote], list[SMTError]]:
            got = await self._quotes(instrs, 0, failures=failures, background=True)
            return got, failures

        got, errors = await self._single_flight(key, run)
        return {s: got[s] for s in instrs if s in got}, _merge_errors(errors)

    @_guard
    async def probe_quote(
        self, symbol: str, asset_class: AssetClass, provider_symbols: dict | None = None
    ) -> Quote:
        """A fresh quote for a symbol that need not be an instrument yet (on-demand
        discovery): same providers and fallback as get_quotes, without the catalog lookup."""
        sym = canonical_symbol(symbol)
        instr = _Instr(sym, AssetClass(asset_class), dict(provider_symbols or {}))
        return (await self._quotes({sym: instr}, 0))[sym]

    async def _fresh_cached_quote(self, sym: str, max_age_s: int, now: datetime) -> Quote | None:
        if max_age_s == 0:  # explicit refresh
            return None
        try:
            meta = await read_quote_meta(self._redis, sym)
        except Exception:
            log.warning("quote cache read failed for %s", sym, exc_info=True)
            return None
        if meta is None:
            return None
        q, fetched_at = meta
        # an off-hours quote keeps an old ts, but was confirmed current at fetched_at
        if (now - max(q.ts, fetched_at)).total_seconds() <= max_age_s:
            return q
        return None

    async def _stale_thresholds(self) -> dict[str, int]:
        """The «quota vecchia» thresholds by asset class, re-read every minute."""
        now = self._clock()
        if self._stale_s is None or now - self._stale_s[0] > STALE_SETTINGS_TTL_S:
            async with self._sm() as session:
                values = {str(ac): await get_stale_threshold(session, ac) for ac in AssetClass}
            self._stale_s = (now, values)
        return self._stale_s[1]

    async def _outdated(self, q: Quote, instr: _Instr, now: datetime) -> bool:
        """Older than its class's «quota vecchia» threshold while its market is open (False
        when that cannot be told)."""
        try:
            limit = (await self._stale_thresholds()).get(str(instr.asset_class))
            return limit is not None and (now - q.ts).total_seconds() > limit \
                and (instr.market is None or market_status(instr.market, now).is_open)
        except Exception:
            log.debug("stale check of %s skipped", q.symbol, exc_info=True)
            return False

    async def _note_quality(self, q: Quote, instr: _Instr, now: datetime) -> list[tuple]:
        """The counted-only classes of an accepted quote: `wide_spread`, `stale`."""
        events = []
        if quality.is_wide(q):
            events.append((q.provider, q.symbol, quality.WIDE_SPREAD))
        if await self._outdated(q, instr, now):
            events.append((q.provider, q.symbol, quality.STALE))
        return events

    async def _store_quote(self, q: Quote) -> None:
        """A provider's answer: written, or (older than the cached quote) dating it."""
        try:
            await write_quote(self._redis, q, confirm=True)
        except Exception:
            log.warning("quote cache write failed for %s", q.symbol, exc_info=True)

    async def _quotes(self, instrs: dict[str, _Instr], max_age_s: int,
                      failures: list[SMTError] | None = None,
                      background: bool = False) -> dict[str, Quote]:
        """Cached quotes first, then the providers in priority order. Each provider quote
        passes the quality guard (marketdata.quality): a `jump` or `disagree` one waits
        for the next providers' consensus and, unconfirmed, is returned `suspect`.
        An outdated one (older than the «quota vecchia» threshold, market open) lets the next
        providers answer: the first of theirs that is not outdated wins, else the freshest
        outdated one goes through the guard as before (09/12/2026 ERG.MI: eToro's rate
        frozen since 06/11 kept Yahoo's current price from ever being asked).

        Each provider gets every symbol still pending in one call (a batch-priced one splits
        it into its own requests and is charged for them), except a provider priced per
        symbol: batches of PER_SYMBOL_QUOTE_BATCH, each admitted on its own. `background`:
        the calls leave BACKGROUND_RESERVE of each bucket (the poller).

        A group (asset class) with symbols no provider served raises its error, unless
        `failures` is given: then the error is appended there and the other groups go on
        (poll_quotes)."""
        result: dict[str, Quote] = {}
        now = datetime.now(UTC)
        for sym, instr in instrs.items():
            age = max_age_s
            if age > 0:
                ac = getattr(instr.asset_class, "value", instr.asset_class)
                age = max(age, POLL_ONLY_FRESH_S.get(str(ac), 0))
            q = await self._fresh_cached_quote(sym, age, now)
            if q is not None:
                result[sym] = q

        pending_all = {s: i for s, i in instrs.items() if s not in result}
        guard = self.guard
        contexts = await guard.contexts(sorted(pending_all))
        for asset_class, group in self._by_class(pending_all).items():
            outcome = _Outcome()  # per asset class: errors never mix across groups
            pending = {i.symbol: i for i in group}
            contests: dict[str, quality.Contest] = {}
            outdated: dict[str, Quote] = {}  # the freshest outdated answer of each symbol
            events: list[tuple] = []
            accepted: list[Quote] = []

            async def accept(q: Quote, pending=pending, events=events, accepted=accepted):
                result[q.symbol] = q
                del pending[q.symbol]
                accepted.append(q)
                events.extend(await self._note_quality(q, instrs[q.symbol], now))
                await self._store_quote(q)
                storico.offer_quote(q)  # the price history: no I/O here, never raises

            for slot, todo in self._quote_batches(await self._plan(asset_class, Capability.quote),
                                                  pending):
                if not todo:
                    continue
                sent: list[tuple[str, str]] = []

                def call(p: DataProvider, todo=todo, sent=sent):
                    sent[:] = self._map_items(p, todo)
                    return p.get_quotes(list(sent))

                got = await self._attempt(slot, outcome, call, batch=sent,
                                          cost=lambda p, items: p.quote_cost(items),
                                          background=background)
                if got is _MISS:
                    continue
                answered: set[str] = set()
                for sym in list(pending):
                    q = got.get(sym)
                    if q is None:
                        continue
                    answered.add(sym)
                    if q.symbol != sym or q.suspect is not None:
                        q = replace(q, symbol=sym, suspect=None)
                    if await self._outdated(q, instrs[sym], now):
                        if sym not in outdated or q.ts > outdated[sym].ts:
                            outdated[sym] = q
                        continue
                    probs = quality.problems(q, asset_class, contexts.get(sym), guard.now())
                    contest = contests.get(sym)
                    if contest is None:
                        if not probs:
                            await accept(q)
                            continue
                        contests[sym] = quality.Contest([(q, probs)])
                        continue
                    decided = contest.offer(q, probs)
                    if decided is None:
                        continue
                    winner, losers = decided
                    for loser, reasons in losers:
                        events.extend((loser.provider, sym, r) for r in reasons)
                    if winner is not q:  # the first one, confirmed by this one
                        accepted.append(q)
                    del contests[sym]
                    await accept(winner)
                missing = sorted({s for s, _ in sent} - answered)
                if missing:  # mappable, yet absent from the answer: a provider failure
                    outcome.errors[slot.name] = "missing: " + ",".join(missing)
                if {i.symbol for i in todo} - {s for s, _ in sent}:  # the rest it cannot map
                    outcome.unsupported = True
            for sym, q in outdated.items():  # no fresher answer: the freshest outdated one
                if sym not in pending or sym in contests:
                    continue
                probs = quality.problems(q, asset_class, contexts.get(sym), guard.now())
                if probs:
                    contests[sym] = quality.Contest([(q, probs)])
                else:
                    await accept(q)
            for sym, contest in contests.items():  # no consensus: passed on as suspect
                q = contest.suspect()
                result[sym] = q
                pending.pop(sym, None)
                log.warning("suspect quote %s from %s (%s)", sym, q.provider, q.suspect)
                await guard.suspected(q)
                await self._store_quote(q)
            await guard.accepted(accepted)
            await guard.record(events)
            if pending:
                err = outcome.error(
                    Capability.quote, {"asset_class": str(asset_class), "symbols": list(pending)}
                )
                if failures is None:  # stop at the first failing group
                    raise err
                failures.append(err)
        return result

    @staticmethod
    def _quote_batches(slots: list[_Slot], pending: dict[str, _Instr]):
        """(slot, symbols still pending) for each provider call of a quote walk, in priority
        order: one call per provider, or batches of PER_SYMBOL_QUOTE_BATCH for a provider priced
        per symbol. Lazy: each batch is cut from what the previous calls left pending."""
        for slot in slots:
            if not pending:
                return
            per_symbol = slot.provider is not None and not slot.provider.quote_batch_max
            if not per_symbol:
                yield slot, list(pending.values())
                continue
            todo = list(pending.values())
            for i in range(0, len(todo), PER_SYMBOL_QUOTE_BATCH):
                batch = [x for x in todo[i:i + PER_SYMBOL_QUOTE_BATCH] if x.symbol in pending]
                yield slot, batch

    # ---------------------------------------------------------------- day changes

    @_guard
    async def get_day_changes(self, symbols: list[str]) -> dict[str, DayChange]:
        """The latest price against the previous close for many symbols at once (the Markets
        page's sector map and movers; information only). Each symbol is cached
        DAY_CHANGE_TTL_S; the missing ones go to the quote providers in priority order that
        have a batch call (`get_day_changes`: Alpaca snapshots, Yahoo v7 quote), in chunks of
        `day_change_chunk`, each chunk costing `day_change_cost` rate-limit tokens. A refused
        token, an error or an unknown symbol only leaves symbols out: never raises for them.
        Unknown or inactive symbols are ignored."""
        wanted = list(dict.fromkeys(canonical_symbol(s) for s in symbols if s and s.strip()))
        if not wanted:
            return {}
        key = "daychg:" + hashlib.sha1(",".join(sorted(wanted)).encode()).hexdigest()
        return await self._single_flight(key, lambda: self._day_changes(wanted))

    async def _day_changes(self, wanted: list[str]) -> dict[str, DayChange]:
        out: dict[str, DayChange] = {}
        try:
            cached = await self._redis.mget([f"daychg:{s}" for s in wanted])
        except Exception:
            log.warning("day change cache read failed", exc_info=True)
            cached = [None] * len(wanted)
        for sym, raw in zip(wanted, cached, strict=True):
            if raw is None:
                continue
            try:
                out[sym] = serialization.loads(
                    raw.decode() if isinstance(raw, bytes) else raw, DayChange)
            except Exception:
                log.warning("day change cache entry for %s undecodable", sym, exc_info=True)
        todo = [s for s in wanted if s not in out]
        if not todo:
            return out
        async with self._sm() as session:
            instrs = {
                i.symbol: _Instr(i.symbol, i.asset_class, dict(i.provider_symbols or {}),
                                 i.market, i.name)
                for i in await session.scalars(select(Instrument).where(
                    Instrument.symbol.in_(todo), Instrument.active.is_(True)))
            }
        for asset_class, group in self._by_class(instrs).items():
            pending = {i.symbol: i for i in group}
            for slot in await self._plan(asset_class, Capability.quote):
                if not pending:
                    break
                p = slot.provider
                if p is None or slot.exhausted is not None \
                        or type(p).get_day_changes is DataProvider.get_day_changes \
                        or p.day_change_chunk <= 0:
                    continue
                try:
                    items = self._map_items(p, list(pending.values()))
                except ProviderUnsupported:
                    continue
                for i in range(0, len(items), p.day_change_chunk):
                    chunk = items[i:i + p.day_change_chunk]
                    if not await self._acquire(slot, p.day_change_cost):
                        log.info("day changes: %s rate limited", slot.name)
                        break  # what is left goes to the next provider
                    try:
                        got = await asyncio.wait_for(
                            p.get_day_changes(chunk), _batch_timeout(len(chunk)))
                    except Exception as e:  # noqa: BLE001 - this chunk only, next provider
                        log.warning("day changes from %s failed: %s", slot.name, _describe(e))
                        await self._served(slot, False)
                        await self._quota_error(slot, e, _describe(e))
                        continue
                    await self._served(slot, True)
                    for sym, _ in chunk:
                        dc = got.get(sym)
                        if dc is None or dc.prev_close <= 0 or sym not in pending:
                            continue
                        out[sym] = dc if dc.symbol == sym else replace(dc, symbol=sym)
                        del pending[sym]
                        await self._cache_write(
                            f"daychg:{sym}", serialization.dumps(out[sym]), DAY_CHANGE_TTL_S)
        return out

    @_guard
    async def get_extended_quote(self, symbol: str) -> ExtendedQuote | None:
        """US equities: the latest pre-market / after-hours price from the first quote
        provider that has one (information only: orders, stops, fills, signals and
        valuation use the regular session). None for other asset classes or when the
        provider has none; cached CACHE_TTL["extended"] seconds, None included."""
        instr = (await self._resolve([symbol]))[canonical_symbol(symbol)]
        if instr.asset_class != AssetClass.us_equity:
            return None

        def call(p: DataProvider):
            if type(p).get_extended is DataProvider.get_extended:
                # raised before the rate limiter: costs the provider no token
                raise ProviderUnsupported(f"{p.name}: extended hours not supported")
            ps = p.map_symbol(instr.symbol, instr.asset_class, instr.override(p.name))
            return p.get_extended(instr.symbol, ps)

        return await self._fetch_one(
            Capability.quote, instr.asset_class, {"symbol": instr.symbol, "extended": True},
            CACHE_TTL["extended"], call, serialization.dumps, _loads_extended,
            {"symbol": instr.symbol},
        )

    # ---------------------------------------------------------------- single symbol

    @_guard
    async def get_bars(
        self, symbol: str, timeframe: Timeframe, start: datetime, end: datetime
    ) -> list[Bar]:
        try:
            tf = Timeframe(timeframe)
        except ValueError:
            raise _invalid("unknown timeframe", timeframe=str(timeframe)) from None
        start, end = _utc(start, "start"), _utc(end, "end")
        if start >= end:
            raise _invalid("start must be before end")
        instr = (await self._resolve([symbol]))[canonical_symbol(symbol)]
        # floor the range so requests made moments apart share one cache entry
        step = min(_TF_DURATION[tf], BARS_FLOOR_MAX)
        start, end = _floor(start, step), _floor(end, step)
        if start >= end:  # the whole range sits inside one step: no bar can start in it
            return []

        kind = STORED_KINDS.get(tf)
        if kind is not None and storico.active():
            stored = await self._stored_bars(instr, kind, start, end)
            if stored is not None:
                head, covered_to = stored
                if head:  # bars read back from the price history: Storico prezzi → Prezzi on the river
                    await pulses.add(self._redis, pulses.STORICO_R, kind)
                if covered_to >= end:
                    return head  # every closed bar of the range is in the database
                tail_from = max(start, _floor(covered_to - TAIL_OVERLAP[tf], step))
                tail = await self._provider_bars(instr, tf, tail_from, end, kind)
                return _join_bars(kind, head, tail, start, end)
        return await self._provider_bars(instr, tf, start, end, kind)

    async def _provider_bars(self, instr: _Instr, tf: Timeframe, start: datetime, end: datetime,
                             kind: str | None) -> list[Bar]:
        coverage = _bars_coverage(instr.asset_class, tf, start, end)

        async def fetch(p: DataProvider, ps: str) -> list[Bar]:
            bars = await _closed_bars(p, (instr.symbol, ps, tf, start, end), tf, instr.market)
            if kind is not None:
                _keep_bars(instr.symbol, kind, p.name, bars, start, end, coverage(bars)[0])
            return bars

        def call(p: DataProvider):
            # the symbol is mapped here, before the rate limiter (an unsupported one costs no token)
            return fetch(p, p.map_symbol(instr.symbol, instr.asset_class, instr.override(p.name)))

        # a cached list is final up to its fetch: it expires when the next bar closes
        return await self._fetch_one(
            Capability.bars, instr.asset_class,
            {"symbol": instr.symbol, "timeframe": tf, "start": start, "end": end},
            bars_cache_ttl(instr.market, tf, _now()), call, _dumps_list, _loads_list(Bar), {"symbol": instr.symbol},
            coverage=coverage,
        )

    async def _stored_bars(self, instr: _Instr, kind: str, start: datetime, end: datetime
                           ) -> tuple[list[Bar], datetime] | None:
        """(the stored closed bars from `start`, up to where the database covers the range) when the coverage holds
        `start`; None otherwise or on any database error (the providers answer, as before)."""
        try:
            async with self._sm() as session:
                until = await history_store.covered_until(session, instr.symbol, kind, start)
                if until is None:
                    return None
                return (await history_store.read_bars(session, instr.symbol, kind, start, min(until, end)),
                        until)
        except Exception:
            log.warning("price history unreadable for %s; providers answer", instr.symbol, exc_info=True)
            return None

    async def history_bars(self, symbol: str, timeframe: Timeframe, start: datetime, end: datetime, *,
                           allow: Callable[[str, quota.Budget | None], Awaitable[bool]] | None = None,
                           only: str | None = None) -> "HistoryAnswer":
        """The closed bars of a range straight from the providers, for the price history's backfill and evening
        refresh: no cache read or write, no copy for Sestante's «raccolta», the same rate limiter and quota
        counting. `allow(provider, budget)` may skip a provider (its quota is kept for the day); `only`: that
        provider alone (the backfill's whole series from one provider). The first complete answer wins, else the
        widest; nothing at all -> `bars` None with the errors."""
        tf = Timeframe(timeframe)
        start, end = _utc(start, "start"), _utc(end, "end")
        instr = (await self._resolve([symbol]))[canonical_symbol(symbol)]
        coverage = _bars_coverage(instr.asset_class, tf, start, end)

        def call(p: DataProvider):
            ps = p.map_symbol(instr.symbol, instr.asset_class, instr.override(p.name))
            return _closed_bars(p, (instr.symbol, ps, tf, start, end), tf, instr.market)

        outcome = _Outcome()
        best: HistoryAnswer | None = None
        skipped = []
        for slot in await self._plan(instr.asset_class, Capability.bars):
            if only is not None and slot.name != only:
                continue
            if slot.provider is not None and allow is not None and not await allow(slot.name, slot.budget):
                skipped.append(slot.name)
                continue
            got = await self._attempt(slot, outcome, call, timeout=BARS_MANY_TIMEOUT_S,  # paged answers
                                      background=True)
            if got is _MISS:
                continue
            complete, rank = coverage(got)
            answer = HistoryAnswer(instr.symbol, got, slot.name, complete, rank, skipped=list(skipped))
            if complete:
                return answer
            if best is None or rank < best.rank:
                best = answer
        if best is not None:  # every provider skipped, also after it (the step is tried again later)
            return replace(best, skipped=list(skipped))
        return HistoryAnswer(instr.symbol, None, None, False, end, dict(outcome.errors),
                             outcome.unsupported, skipped)

    async def history_bars_many(self, symbols: list[str], timeframe: Timeframe, start: datetime, end: datetime, *,
                                allow: Callable[[str, quota.Budget | None], Awaitable[bool]] | None = None
                                ) -> tuple[dict[str, "HistoryAnswer"], int]:
        """`history_bars` for many symbols in one provider request per asset class: only when the first provider
        of the class's bars priority (enabled, allowed by `allow`) can serve many symbols at once
        (`DataProvider.bars_batch`). Returns (the complete answers, the requests made): a symbol left out (no
        batch provider, a failure, a history that starts late) goes through `history_bars`, provider by
        provider. One request takes one rate-limit token and counts once in the quota, whatever its pages."""
        tf = Timeframe(timeframe)
        start, end = _utc(start, "start"), _utc(end, "end")
        instrs = await self._resolve(symbols)
        out: dict[str, HistoryAnswer] = {}
        requests = 0
        for asset_class, group in self._by_class(instrs).items():
            slot = None
            for s in await self._plan(asset_class, Capability.bars):
                if s.provider is None:
                    continue
                if allow is None or await allow(s.name, s.budget):
                    slot = s
                break  # only the first provider: the others are history_bars' fallbacks
            if slot is None or slot.provider is None or slot.provider.bars_batch <= 0:
                continue
            provider = slot.provider
            coverage = _bars_coverage(asset_class, tf, start, end)
            group = sorted(group, key=lambda i: i.symbol)
            for i in range(0, len(group), provider.bars_batch):
                chunk = group[i:i + provider.bars_batch]
                by_sym = {inst.symbol: inst for inst in chunk}

                def call(p: DataProvider, chunk=chunk):
                    items = []
                    for inst in chunk:
                        try:
                            items.append((inst.symbol, p.map_symbol(inst.symbol, inst.asset_class,
                                                                    inst.override(p.name))))
                        except ProviderUnsupported:
                            continue
                    if not items:
                        raise ProviderUnsupported("no symbol of the batch")
                    return p.get_bars_many(items, tf, start, end)

                outcome = _Outcome()
                got = await self._attempt(slot, outcome, call, timeout=BARS_MANY_TIMEOUT_S, background=True)
                requests += 1 if not outcome.unsupported else 0
                if got is _MISS:
                    continue
                now = _now()
                for sym, bars in got.items():
                    inst = by_sym.get(sym)
                    if inst is None:
                        continue
                    closed = [b for b in bars if bar_is_closed(inst.market, tf, b.ts, now)]
                    complete, rank = coverage(closed)
                    if complete:
                        out[sym] = HistoryAnswer(sym, closed, slot.name, True, rank)
        return out, requests

    @_guard
    async def get_fundamentals(self, symbol: str, *, background: bool = False, fresh: bool = False,
                               served: dict[str, str] | None = None) -> Fundamentals:
        """`background`: a bulk reader (the lab's nightly snapshot) leaves BACKGROUND_RESERVE of the bucket to the
        quotes and the other readers. `fresh`: not from the cache (the snapshot keeps one row per day: never the
        previous night's answer again). `served` gets "provider": who answered (or "cache")."""
        instr = (await self._resolve([symbol]))[canonical_symbol(symbol)]

        def call(p: DataProvider):
            ps = p.map_symbol(instr.symbol, instr.asset_class, instr.override(p.name))
            return p.get_fundamentals(instr.symbol, ps)

        return await self._fetch_one(
            Capability.fundamentals, instr.asset_class, {"symbol": instr.symbol},
            CACHE_TTL["fundamentals"], call, serialization.dumps,
            lambda s: serialization.loads(s, Fundamentals), {"symbol": instr.symbol}, background=background,
            fresh=fresh, served=served,
        )

    # ---------------------------------------------------------------- multi symbol

    async def _per_group(
        self, capability: Capability, symbols: list[str], key_args: dict, ttl: int,
        make_call, dumps, loads,
        coverage: Callable[[Any], tuple[bool, Any]] | None = None,
        timeout_for: Callable[[int], float] | None = None,
    ) -> list:
        """Fetch per asset class and merge. A class with no enabled provider for the
        capability (nothing attempted) contributes nothing; a real failure raises.
        `timeout_for`, when given, maps a group's symbol count to its provider timeout."""
        instrs = await self._resolve(symbols)
        merged: list = []
        for asset_class, group in self._by_class(instrs).items():
            syms = sorted(i.symbol for i in group)
            outcome = _Outcome()
            got = await self._fetch(
                capability, asset_class, {"symbols": syms, **key_args}, ttl,
                make_call(group), dumps, loads, outcome, coverage=coverage,
                timeout=timeout_for(len(syms)) if timeout_for is not None else None,
            )
            if got is _MISS:
                if not outcome.attempted:
                    continue
                raise outcome.error(capability, {"symbols": syms})
            merged.extend(got)
        return merged

    @_guard
    async def get_news(self, symbols: list[str], limit: int = 20) -> list[NewsItem]:
        _positive(limit, "limit")
        if not symbols:
            return []
        items = await self._per_group(
            # "v": cache entries from before the relevance check are not reused
            Capability.news, symbols, {"limit": limit, "v": 2}, CACHE_TTL["news"],
            lambda group: lambda p: self._provider_news(p, group, limit),
            _dumps_list, _loads_list(NewsItem),
            # an empty answer is not final: ask the next provider (all empty -> empty)
            coverage=lambda result: (bool(result), 0),
        )
        seen: set[str] = set()
        unique = []
        for n in sorted(items, key=lambda n: n.ts, reverse=True):
            if n.id not in seen:
                seen.add(n.id)
                unique.append(n)
        return unique[:limit]

    async def _provider_news(
        self, p: DataProvider, group: list[_Instr], limit: int
    ) -> list[NewsItem]:
        items = await p.get_news(self._map_items(p, group), limit)
        if not p.news_tags_unverified:
            storico_dati.keep_news(p.name, items)  # the «storico dei dati»: no I/O here, never raises
            return items
        # bare-ticker tags: keep a symbol only when the text names that instrument (the
        # Questcorp Mining item tagged "QQQ" is not about the Invesco QQQ ETF)
        names = {i.symbol: i.name for i in group}
        kept: list[NewsItem] = []
        for n in items:
            text = f"{n.headline}\n{n.summary or ''}"
            syms = tuple(s for s in n.symbols if mentions(text, s, names.get(s)))
            if syms:
                kept.append(n if syms == n.symbols else replace(n, symbols=syms))
        storico_dati.keep_news(p.name, kept)
        return kept

    @_guard
    async def get_calendar(
        self, symbols: list[str], start: date, end: date
    ) -> list[CalendarEvent]:
        if not isinstance(start, date) or not isinstance(end, date) or start > end:
            raise _invalid("start must be a date not after end")
        if not symbols:
            return []
        events = await self._per_group(
            Capability.calendar, symbols, {"start": start, "end": end},
            CACHE_TTL["calendar"],
            lambda group: lambda p: self._provider_calendar(p, group, start, end),
            _dumps_list, _loads_list(CalendarEvent),
            timeout_for=_calendar_timeout,
        )
        return sorted(events, key=lambda e: (e.date, e.symbol, e.kind))

    async def _provider_calendar(
        self, p: DataProvider, group: list[_Instr], start: date, end: date
    ) -> list[CalendarEvent]:
        events = await p.get_calendar(self._map_items(p, group), start, end)
        # the earnings dates go to the «storico dei dati» (no I/O here, never raises)
        storico_dati.keep_events(lambda: storico_dati.earnings_rows(p.name, events), origin="px")
        return events

    # ---------------------------------------------------------------- fx

    @_guard
    async def get_fx_rate(self, base: str, quote: str) -> Decimal:
        if not isinstance(base, str) or not isinstance(quote, str):
            raise _invalid("currencies must be strings")
        base, quote = base.strip().upper(), quote.strip().upper()
        if not base or not quote:
            raise _invalid("currencies must not be empty")
        if base == quote:
            return Decimal(1)
        return await self._fetch_one(
            Capability.fx, AssetClass.forex, {"base": base, "quote": quote},
            CACHE_TTL["fx"], lambda p: p.get_fx_rate(base, quote), str, Decimal,
            {"base": base, "quote": quote},
        )

    @_guard
    async def get_fx_rate_on(self, base: str, quote: str, day: date) -> Decimal:
        """The reference rate of `day` (providers with dated rates: Frankfurter, the ECB
        rate, the previous business day's on a weekend or holiday); cached a day once the
        day is over (a rate of today may still change)."""
        if not isinstance(base, str) or not isinstance(quote, str):
            raise _invalid("currencies must be strings")
        if not isinstance(day, date) or isinstance(day, datetime):
            raise _invalid("day must be a date")
        base, quote = base.strip().upper(), quote.strip().upper()
        if not base or not quote:
            raise _invalid("currencies must not be empty")
        if base == quote:
            return Decimal(1)
        ttl = CACHE_TTL["fx"] if day >= _now().date() else 86400
        return await self._fetch_one(
            Capability.fx, AssetClass.forex,
            {"base": base, "quote": quote, "day": day.isoformat()}, ttl,
            lambda p: p.get_fx_rate_on(base, quote, day), str, Decimal,
            {"base": base, "quote": quote, "day": day.isoformat()},
        )

    # ---------------------------------------------------------------- all classes

    async def _across_classes(
        self, capability: Capability, classes: list[AssetClass], key_args: dict, ttl: int,
        call, dumps, loads, details: dict,
    ) -> list:
        """Run per asset class, merge successes; fail only when no class succeeded."""
        outcome = _Outcome()
        memo: dict[str, Any] = {}  # one call per provider even if it serves many classes
        merged: list = []
        succeeded = False
        for ac in classes:
            got = await self._fetch(
                capability, ac, key_args, ttl, call, dumps, loads, outcome, memo
            )
            if got is not _MISS:
                succeeded = True
                merged.extend(got)
        if not succeeded:
            raise outcome.error(capability, details)
        return merged

    @_guard
    async def search(self, query: str, limit: int = 20) -> list[InstrumentHit]:
        _positive(limit, "limit")
        if not isinstance(query, str) or not query.strip():
            raise _invalid("query must not be empty")
        q = query.strip()
        hits = await self._across_classes(
            Capability.search, list(BASE_ASSET_CLASSES), {"query": q, "limit": limit},
            CACHE_TTL["search"], lambda p: p.search(q, limit),
            _dumps_list, _loads_list(InstrumentHit), {"query": q},
        )
        seen: set[str] = set()
        unique = []
        for h in hits:
            if h.symbol not in seen:
                seen.add(h.symbol)
                unique.append(h)
        return unique[:limit]

    @_guard
    async def screen(self, f: ScreenFilter) -> list[dict]:
        if not isinstance(f, ScreenFilter):
            raise _invalid("filter must be a ScreenFilter")
        _positive(f.limit, "limit")
        classes = [f.asset_class] if f.asset_class is not None else list(BASE_ASSET_CLASSES)
        rows = await self._across_classes(
            Capability.screener, classes, {"filter": f}, CACHE_TTL["screener"],
            lambda p: p.screen(f), _dumps_rows, _loads_rows, {},
        )
        seen: set = set()
        unique = []
        for r in rows:
            key = r.get("symbol")
            if key is not None and key in seen:
                continue
            seen.add(key)
            unique.append(r)
        return unique[: f.limit]

    # ---------------------------------------------------------------- streaming / health

    @_guard
    async def quote_batch_max(self, asset_class: AssetClass) -> int:
        """Symbols per polled chunk the first usable quote provider of the class serves for
        a fixed price (DataProvider.quote_batch_max; 0: none, the poller's small chunks).
        A provider rate limited, demoted or exhausted goes last (_demote), so a fallback to
        per-symbol providers brings the small chunks back."""
        for slot in await self._plan(AssetClass(asset_class), Capability.quote):
            if slot.provider is not None and slot.exhausted is None \
                    and slot.build_error is None:
                return max(0, int(slot.provider.quote_batch_max))
        return 0

    async def provider_for_stream(self, asset_class: AssetClass) -> DataProvider | None:
        for slot in await self._plan(AssetClass(asset_class), Capability.stream):
            if slot.provider is not None:
                return slot.provider
        return None

    async def _health(
        self, name: str, provider: DataProvider
    ) -> tuple[str, bool | None, str | None]:
        """(name, ok, error); ok is None when the provider has no health check."""
        try:
            await asyncio.wait_for(provider.health_check(), PROVIDER_TIMEOUT_S)
            return name, True, None
        except ProviderUnsupported:
            return name, None, None
        except Exception as e:  # noqa: BLE001 - recorded via record_health
            return name, False, _describe(e)

    @_guard
    async def check_health(self) -> dict[str, bool]:
        """Health-check every enabled, registered connector and record the outcome.

        Providers that do not implement health_check are left untouched.
        """
        targets: list[tuple[str, DataProvider]] = []
        build_failures: list[tuple[str, bool | None, str | None]] = []
        async with self._sm() as session:
            for c in await list_connectors(session):
                cls = PROVIDERS.get(c.name)
                if not c.enabled or cls is None:
                    continue
                try:
                    targets.append((c.name, await self._provider(session, c.name, cls)))
                except Exception as e:  # noqa: BLE001 - recorded via record_health
                    build_failures.append((c.name, False, _describe(e)))
        checks = await asyncio.gather(*(self._health(n, p) for n, p in targets))
        results = build_failures + [(n, ok, err) for n, ok, err in checks if ok is not None]
        async with self._sm() as session:
            for name, ok, err in results:
                await record_health(session, name, ok, err)
            await session.commit()
        return {name: ok for name, ok, _ in results}
