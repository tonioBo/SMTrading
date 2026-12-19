"""Admin API «Segnali»: how close each approved strategy is to an entry (signals.service).
Read-only (a viewer can read it).

`GET /api/signals` → {as_of, portfolios: [{portfolio_id, portfolio_name, portfolio_code, strategies:
[{ref, name, type, params, timeframe, status, symbols: [{symbol, last, indicator,
value_closed, value_now, threshold, direction, distance, triggered_closed, triggered_now,
as_of, position: {qty, avg_price}|null, open_entry, exit: {rule, value, threshold,
distance, triggered}|null (only in position), filters: [{rule, value, threshold,
passed}] (the entry filters; empty without)}], intraday, lab_status (only a lab strategy:
sperimentale | new | new_reale)}]}]}: numbers as strings,
`intraday` true for a strategy on an intraday timeframe of a portfolio with mode A on
(INTRADAY_TIMEFRAMES, `intraday_enabled`), value_now null
without a forming bar (market closed,
stale quote...). Portfolios by name (a strategy without portfolio last, portfolio_id
null). The answer is fresh for CACHE_TTL_S: open tabs refreshing every minute cost one
computation per minute; `as_of` is when it was computed. It stays in Redis KEEP_S: an
answer older than CACHE_TTL_S is served at once and recomputed in the background (one at a
time), so no tab waits the 16-17 s of a computation (04/12/2026) once there is an answer.
Only a cold cache (none, or older than KEEP_S) computes while the caller waits
(get_active_signals waits at most its WAIT_S, `cached_body_within`).

The cache is kept warm in the agents' hours (`SignalsWarmer`, in the API process, revisione
velocità 15/12/2026): the agents call get_active_signals every one to four hours, so 19 of 79
calls found the cache cold and answered «computing, call again» after 8 s. Every WARM_EVERY_S
between WARM_FROM and WARM_TO (Rome, every day: the agents work at weekends too, crypto) an
answer older than CACHE_TTL_S is recomputed in the background, as a page read does; a fresh one
(an open tab) is left alone. At most 6 computations an hour, through the router's caches.
"""

import asyncio
import json
import logging
from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime, time
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Request
from redis.exceptions import RedisError
from sqlalchemy import select

from smtrading.admin.auth import DbSession, RedisClient, require_access
from smtrading.admin.common import page_lock
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.intraday.models import INTRADAY_TIMEFRAMES
from smtrading.mcp.dto import to_jsonable
from smtrading.portfolios.models import Portfolio, general_portfolio_ids
from smtrading.signals.service import (
    StrategySignal,
    SymbolSignal,
    portfolios_with_strategies,
    strategy_signals,
)

log = logging.getLogger("smtrading.admin.signals")
router = APIRouter(prefix="/api", tags=["signals"], dependencies=[Depends(require_access)])

CACHE_KEY = "signals:v4"  # v2: `exit`; v3: `filters`; v4: `intraday`
CACHE_TTL_S = 60
KEEP_S = 30 * 60  # a stale answer served while the new one is computed (> WARM_EVERY_S, twice)
WARM_EVERY_S = 10 * 60
WARM_FROM, WARM_TO = time(7, 30), time(23, 30)  # Rome: the agents' calls 06/12-14/12 were 08:05-23:13
ROME = ZoneInfo("Europe/Rome")
_refreshing: set[asyncio.Task] = set()  # background recomputations (kept referenced)
_cold: asyncio.Task | None = None  # the cold-cache computation of `cached_body_within`


_WATCH_ONLY = ("triggered_prev", "exit_prev")  # the intraday watch's, not the page's


def _public(row: SymbolSignal) -> dict[str, Any]:
    out = asdict(row)
    for k in _WATCH_ONLY:
        out.pop(k)
    return out


def _payload(items: list[StrategySignal], as_of: datetime,
             intraday_ids: frozenset = frozenset(), codes: dict | None = None) -> dict[str, Any]:
    groups: dict[Any, dict[str, Any]] = {}
    for s in items:
        g = groups.setdefault(s.portfolio_id, {
            "portfolio_id": s.portfolio_id, "portfolio_name": s.portfolio_name,
            "portfolio_code": (codes or {}).get(s.portfolio_id),
            "strategies": [],
        })
        g["strategies"].append({
            "ref": s.ref, "name": s.name, "type": s.type, "params": s.params,
            "timeframe": s.timeframe, "status": s.status,
            "symbols": [_public(r) for r in s.symbols],
            "intraday": s.timeframe in INTRADAY_TIMEFRAMES and s.portfolio_id in intraday_ids,
            **({"lab_status": s.lab_status} if s.lab_status else {}),
            **({"unread": s.unread} if s.unread else {}),
        })
    return to_jsonable({"as_of": as_of, "portfolios": list(groups.values())})


@router.get("/signals")
async def signals(request: Request, session: DbSession, redis: RedisClient) -> dict:
    """The page's and the dashboard's: the general views' portfolios only (owner 09/12,
    the real-money ones; a group without a portfolio stays); the cached body the other
    readers share keeps every portfolio."""
    body = await signals_body(request, session, redis)
    general = {str(i) for i in await session.scalars(general_portfolio_ids())}
    return {**body, "portfolios": [g for g in body.get("portfolios", [])
                                   if g.get("portfolio_id") is None
                                   or str(g["portfolio_id"]) in general]}


async def cached_signals(redis) -> dict | None:
    """The cached answer of GET /api/signals, None when there is none (never computes)."""
    try:
        cached = await redis.get(CACHE_KEY)
    except RedisError:
        log.warning("signals cache read failed", exc_info=True)
        return None
    return json.loads(cached) if cached is not None else None


def _fresh(body: dict, now: datetime) -> bool:
    try:
        as_of = datetime.fromisoformat(body["as_of"])
    except (KeyError, TypeError, ValueError):
        return False
    return (now - as_of).total_seconds() <= CACHE_TTL_S


def _refresh_soon(sessionmaker, router_, redis) -> None:
    """Recompute in the background, unless a recomputation is already running."""
    if page_lock(CACHE_KEY).locked() or _refreshing:
        return

    async def run() -> None:
        async with page_lock(CACHE_KEY):
            body = await cached_signals(redis)
            if body is not None and _fresh(body, datetime.now(UTC)):
                return
            try:
                async with sessionmaker() as session:
                    await _compute_signals(router_, session, redis)
            except Exception:
                log.warning("signals background refresh failed", exc_info=True)

    task = asyncio.create_task(run())
    _refreshing.add(task)
    task.add_done_callback(_refreshing.discard)


async def signals_body(request: Request, session, redis) -> dict:
    """The GET /api/signals answer (see `cached_body`)."""
    return await cached_body(redis, request.app.state.sessionmaker,
                             request.app.state.mcp_runtime.router, session)


async def _cached_or_refresh(redis, sessionmaker, router_) -> dict | None:
    """The cached answer (a stale one recomputed in the background), None on a cold cache."""
    body = await cached_signals(redis)
    if body is not None and not _fresh(body, datetime.now(UTC)):
        _refresh_soon(sessionmaker, router_, redis)
    return body


async def cached_body(redis, sessionmaker, router_, session) -> dict:
    """The signals answer for the page: a fresh cached one; a stale one at once (recomputed in
    the background); else computed now (once at a time: callers asking together wait for it,
    then read it from the cache) and cached. get_active_signals uses `cached_body_within`."""
    if (body := await _cached_or_refresh(redis, sessionmaker, router_)) is not None:
        return body
    async with page_lock(CACHE_KEY):
        if (body := await cached_signals(redis)) is not None:
            return body
        return await _compute_signals(router_, session, redis)


def _log_failure(task: asyncio.Task) -> None:
    if not task.cancelled() and (exc := task.exception()) is not None:
        log.warning("signals computation failed", exc_info=exc)


def _cold_computation(sessionmaker, router_, redis) -> asyncio.Task:
    """The cold-cache computation as a task of its own: its own session (not the caller's,
    closed when the caller gives up waiting), under the page lock (one computation with the
    page's and the background refresh's), the one already running reused. Its failure is
    logged (and raised to whoever still awaits it)."""
    global _cold
    if _cold is not None and not _cold.done() and _cold.get_loop() is asyncio.get_running_loop():
        return _cold

    async def run() -> dict:
        async with page_lock(CACHE_KEY):
            if (body := await cached_signals(redis)) is not None:
                return body
            async with sessionmaker() as session:
                return await _compute_signals(router_, session, redis)

    _cold = asyncio.create_task(run())
    _cold.add_done_callback(_log_failure)
    return _cold


async def cached_body_within(redis, sessionmaker, router_, wait_s: float) -> dict | None:
    """`cached_body` for a caller that must not wait long (get_active_signals: an MCP tool
    timeout drops all the agent's tools). On a cold cache the computation runs in the
    background (`_cold_computation`) and is awaited at most `wait_s` seconds: None when it
    has not finished by then. It is not cancelled: it goes on and fills the cache, so a later
    call answers at once."""
    if (body := await _cached_or_refresh(redis, sessionmaker, router_)) is not None:
        return body
    task = _cold_computation(sessionmaker, router_, redis)
    try:
        return await asyncio.wait_for(asyncio.shield(task), wait_s)
    except TimeoutError:
        return None


async def _compute_signals(router_, session, redis) -> dict:
    if router_ is None:
        raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE, "dati di mercato non disponibili")
    now = datetime.now(UTC)
    items = await strategy_signals(session, router_, now)
    intraday_ids = frozenset(await session.scalars(
        select(Portfolio.id).where(Portfolio.intraday_enabled.is_(True))))
    pids = [s.portfolio_id for s in items if s.portfolio_id is not None]
    codes = dict((await session.execute(
        select(Portfolio.id, Portfolio.code).where(Portfolio.id.in_(pids)))).all()) if pids else {}
    body = _payload(items, now, intraday_ids, codes)
    try:
        await redis.set(CACHE_KEY, json.dumps(body), ex=KEEP_S)
    except RedisError:
        log.warning("signals cache write failed", exc_info=True)
    return body


class SignalsWarmer:
    """Keeps the signals answer warm in the agents' hours (see the module docstring)."""

    def __init__(self, sessionmaker, router_, redis, *,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC),
                 every_s: float = WARM_EVERY_S) -> None:
        self._sm, self._router, self._redis = sessionmaker, router_, redis
        self._clock, self._every_s = clock, every_s

    async def tick(self) -> bool:
        """True when a recomputation was started."""
        now = self._clock()
        if not WARM_FROM <= now.astimezone(ROME).time() < WARM_TO:
            return False
        body = await cached_signals(self._redis)
        if body is not None and _fresh(body, now):
            return False
        async with self._sm() as session:
            if not await portfolios_with_strategies(session, now):
                return False  # nothing to compute (and no provider requests for nothing)
        _refresh_soon(self._sm, self._router, self._redis)
        return True

    async def run(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:
                log.warning("signals warm-up failed", exc_info=True)
            await asyncio.sleep(self._every_s)
