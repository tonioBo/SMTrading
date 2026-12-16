"""How a tool opens a data source: its connector row decides (off = «fonte disattivata»),
its rate limit admits each request (the token bucket `rl:<name>` of the market-data
providers, counted in the provider quotas), and the outcome of the requests becomes the
connector's health (ok / error and the last error, on the «Connettori» page) and one
pulse of the connector on the «Fiume dei flussi» (`marketdata.served`).

Errors leave as SMTError PROVIDER_UNAVAILABLE with a plain Italian message and
`details.source` (`details.reason`: disabled | not_configured | rate_limited); never a URL
or a key. Redis failures never block a read (fail open, logged).
"""

import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.common.config import get_settings
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.connectors.models import Connector
from smtrading.connectors.service import get_connector_config, record_health
from smtrading.datasources.base import (
    DATA_SOURCES,
    TIMEOUT_S,
    DataSource,
    NotConfigured,
    SourceError,
)
from smtrading.marketdata import quota, served
from smtrading.marketdata.ratelimit import acquire

log = logging.getLogger(__name__)


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=TIMEOUT_S, follow_redirects=True)


# the HTTP client of every data-source call (tests put a fake transport here)
client_factory: Callable[[], httpx.AsyncClient] = _client


def unavailable(name: str, message: str, reason: str | None = None) -> SMTError:
    details: dict[str, Any] = {"source": name}
    if reason:
        details["reason"] = reason
    return SMTError(ErrorCode.PROVIDER_UNAVAILABLE, message, details)


def build(cls: type[DataSource], config: dict, http: httpx.AsyncClient, redis: Any = None,
          admit=None) -> DataSource:
    """The source with its stored config plus what it takes from the settings (`.env`)."""
    return cls({**config, **cls.settings_config(get_settings())}, http, redis, admit)


async def _record(sessionmaker: async_sessionmaker[AsyncSession], name: str, ok: bool,
                  error: str | None) -> None:
    try:
        async with sessionmaker() as s:
            await record_health(s, name, ok, error)
            await s.commit()
    except Exception:
        log.warning("data source %s: health not recorded", name, exc_info=True)


@dataclass(frozen=True)
class Prepared:
    """What `use_source` needs from the database, read before any request: a read that
    goes on in the background never touches the caller's session."""
    name: str
    rate: int
    config: dict


async def prepare_source(session: AsyncSession, name: str) -> Prepared:
    """The connector row (off = «fonte disattivata») and its config, from `session`."""
    cls = DATA_SOURCES[name]
    conn = await session.get(Connector, name)
    if conn is None or not conn.enabled:
        raise unavailable(name, f"{cls.label}: fonte disattivata nella pagina Connettori",
                          "disabled")
    rate = conn.rate_limit_per_min or cls.default_rate_limit_per_min
    config = await get_connector_config(session, name)
    extra = await cls.session_config(session)
    return Prepared(name, rate, {**config, **extra} if extra else config)


@asynccontextmanager
async def use_source(prep: Prepared, sessionmaker: async_sessionmaker[AsyncSession],
                     redis: Any) -> AsyncIterator[DataSource]:
    """The source ready for requests; no session of the caller is used (the health is
    written in a session of its own)."""
    name = prep.name
    cls = DATA_SOURCES[name]

    async def admit() -> None:
        try:
            ok = await acquire(redis, name, prep.rate)
        except Exception:
            log.warning("data source %s: rate limit unreadable, request allowed", name,
                        exc_info=True)
            ok = True
        if not ok:
            raise unavailable(name, f"{cls.label}: troppe richieste in questo minuto, "
                                    "riprova tra poco", "rate_limited")
        try:
            await quota.count(redis, name, 1)
        except Exception:
            log.warning("data source %s: quota not counted", name, exc_info=True)

    async with client_factory() as http:
        src = build(cls, prep.config, http, redis, admit)
        try:
            yield src
        except SourceError as e:
            raise unavailable(name, str(e)) from None
        except NotConfigured as e:
            raise unavailable(name, str(e), "not_configured") from None
        finally:
            for other, outcome in src.other_outcomes.items():  # e.g. the bus the local model went through
                await _record(sessionmaker, other, *outcome)
            if src.outcome is not None:
                await _record(sessionmaker, name, *src.outcome)
                # the «Fiume dei flussi» pulse: a real read (a cache hit leaves no outcome)
                await served.record(redis, name, served.READ, src.outcome[0])


@asynccontextmanager
async def open_source(session: AsyncSession, sessionmaker: async_sessionmaker[AsyncSession],
                      redis: Any, name: str) -> AsyncIterator[DataSource]:
    async with use_source(await prepare_source(session, name), sessionmaker, redis) as src:
        yield src
