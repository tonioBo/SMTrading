"""Helpers shared by the admin routers: validation errors, the handler transaction, the
per-request quote sources and the masking/merging of connector secrets.

Two quote sources: `Quotes` (the engine's freshness, max_age 5 s: order previews, cash
moves, resets, anything that decides) and `DisplayQuotes` for the portal's read-only
pages (dashboard, portfolios, positions, …): a cached quote up to DISPLAY_MAX_AGE_S old is
used as is, so the pages read what the worker's streams and poller keep in Redis instead
of spending the providers' tokens (several tabs refreshing every few seconds starved the
worker's poller). Older or missing quotes are still fetched.
"""

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Annotated, Any

from fastapi import Depends, Request
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.engine.quotesource import MemoQuoteSource
from smtrading.events import discard_post_commit, dispatch_post_commit, forget_page_caches

log = logging.getLogger("smtrading.admin.common")


def _invalid(field: str, message: str) -> SMTError:
    return SMTError(ErrorCode.INVALID_ORDER, message, {"field": field})


def get_quotes(request: Request) -> MemoQuoteSource:
    """A fresh per-request memo over the app's quote source (the MarketDataRouter)."""
    return MemoQuoteSource(request.app.state.mcp_runtime.qs)


Quotes = Annotated[MemoQuoteSource, Depends(get_quotes)]

# a quote the poller (every 5 s) or a stream refreshed within a minute is good for display
DISPLAY_MAX_AGE_S = 60


class DisplayQuoteSource:
    """A quote source for display: get_quotes accepts cached quotes up to
    DISPLAY_MAX_AGE_S old (never less than what the caller asks); everything else (fx,
    calendar, extended hours, …) passes through unchanged."""

    def __init__(self, qs: Any, max_age_s: int = DISPLAY_MAX_AGE_S) -> None:
        self._qs = qs
        self._max_age_s = max_age_s

    async def get_quotes(self, symbols: list[str], *, max_age_s: int = 5) -> dict:
        return await self._qs.get_quotes(symbols, max_age_s=max(max_age_s, self._max_age_s))

    def __getattr__(self, name: str) -> Any:
        return getattr(self._qs, name)


def display_quotes(qs: Any) -> MemoQuoteSource:
    """A per-request memo over `qs` with the display freshness."""
    return MemoQuoteSource(DisplayQuoteSource(qs))


def get_display_quotes(request: Request) -> MemoQuoteSource:
    return display_quotes(request.app.state.mcp_runtime.qs)


DisplayQuotes = Annotated[MemoQuoteSource, Depends(get_display_quotes)]


@asynccontextmanager
async def _transaction(session: AsyncSession, redis) -> AsyncIterator[None]:
    """Commit and dispatch the post-commit effects; roll back and drop them on error."""
    try:
        yield
    except BaseException:
        await session.rollback()
        discard_post_commit(session)
        raise
    await session.commit()
    await forget_page_caches(redis)
    await dispatch_post_commit(session, redis)


# --- short page caches ------------------------------------------------------------------

# the keys cached with `cached_page` are listed in events.PAGE_CACHE_KEYS: dropped after
# each admin write (`_transaction`) and with every published event
_page_locks: dict[str, tuple[asyncio.AbstractEventLoop, asyncio.Lock]] = {}


def page_lock(key: str) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    held = _page_locks.get(key)
    if held is None or held[0] is not loop:  # a lock belongs to one event loop
        held = _page_locks[key] = (loop, asyncio.Lock())
    return held[1]


async def cached_page(
    redis, key: str, ttl_s: float, compute: Callable[[], Awaitable[dict]]
) -> dict:
    """A read-only page body kept `ttl_s` seconds in Redis, computed once at a time (the
    API runs one process: an asyncio lock per key makes N tabs asking at once wait for
    one computation). A Redis error only skips the cache."""

    async def read() -> dict | None:
        try:
            raw = await redis.get(key)
        except (RedisError, OSError):
            log.warning("page cache %s unreadable", key, exc_info=True)
            return None
        return json.loads(raw) if raw is not None else None

    if (body := await read()) is not None:
        return body
    async with page_lock(key):
        if (body := await read()) is not None:
            return body
        body = await compute()
        try:
            await redis.set(key, json.dumps(body), px=max(int(ttl_s * 1000), 1))
        except (RedisError, OSError, TypeError, ValueError):
            log.warning("page cache %s not written", key, exc_info=True)
        return body


# --- connector secrets ------------------------------------------------------------------

MASK = "••••"
# a config key containing one of these (case-insensitive) holds a secret
SECRET_HINTS = ("key", "secret", "token", "pem", "password")


def is_secret(key: str) -> bool:
    return any(h in key.lower() for h in SECRET_HINTS)


def mask_value(value: Any) -> str:
    """'••••' + the last 4 characters ('••••' alone when the value has 4 or fewer)."""
    text = str(value)
    return MASK + text[-4:] if len(text) > 4 else MASK


def _mask(value: Any, key: str | None) -> Any:
    """Masks secret leaves at any depth; a secret key passes down into its lists."""
    if isinstance(value, dict):
        return {k: _mask(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [_mask(v, key) for v in value]
    if key is not None and is_secret(key) and value not in (None, ""):
        return mask_value(value)
    return value


def mask_config(config: dict[str, Any]) -> dict[str, Any]:
    return {k: _mask(v, k) for k, v in config.items()}


def secret_values(value: Any, key: str | None = None) -> list[str]:
    """Every secret leaf of a config, as text (longest first, for redaction)."""
    if isinstance(value, dict):
        found = [x for k, v in value.items() for x in secret_values(v, k)]
    elif isinstance(value, list):
        found = [x for v in value for x in secret_values(v, key)]
    elif key is not None and is_secret(key) and value not in (None, ""):
        found = [str(value)]
    else:
        found = []
    return sorted(set(found), key=len, reverse=True)


def redact(text: str, secrets: list[str]) -> str:
    for s in secrets:
        text = text.replace(s, MASK)
    return text


def _masked_invalid(key: str) -> SMTError:
    return _invalid("config", f"valore mascherato non valido per {key}")


def _merge(new: Any, stored: Any, key: str | None) -> Any:
    """`new` with masked secrets replaced by the stored value; omitted secret keys keep the
    stored value, an explicit null removes a secret. Recurses into dicts and lists."""
    if isinstance(new, dict):
        old = stored if isinstance(stored, dict) else {}
        out: dict[str, Any] = {}
        for k, v in old.items():
            if k not in new and is_secret(k):
                out[k] = v
        for k, v in new.items():
            if v is None and is_secret(k):
                continue
            out[k] = _merge(v, old.get(k), k)
        return out
    if isinstance(new, list):
        old = stored if isinstance(stored, list) else []
        return [_merge(v, old[i] if i < len(old) else None, key) for i, v in enumerate(new)]
    if key is not None and is_secret(key) and isinstance(new, str) and new.startswith(MASK):
        if stored in (None, "") or new != mask_value(stored):
            raise _masked_invalid(key)
        return stored
    return new


def merge_config(new: dict[str, Any], stored: dict[str, Any]) -> dict[str, Any]:
    return _merge(new, stored, None)
