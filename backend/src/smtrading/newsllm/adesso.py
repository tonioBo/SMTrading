"""The work running on the GPU right now, for the panel «Adesso» of «Elaborazioni GPU» (owner 09/12): one small Redis
record per job, written while it runs and cleared at its end (a TTL ends a record whose job died midway).

    gpu:adesso:<lavoro>  {lavoro: giro | recupero | ripasso | podcast | fonti_eu | umore | documenti, iniziato_at,
                          aggiornato_at, fatti, totale, fase,
                          edizione}

`giro` (the 15-minute round), `recupero` (a nightly backfill batch) and `ripasso` (a nightly batch of the archive read
again; its `totale` is the whole archive left, `fatti` this batch's) are written by `classify.classify_batch`: the
news done after each one (a Redis write per news item, never Postgres); `podcast` by `servizio.genera` (`seguito`),
its phase: fatti → testo → voce (the voice service reads and mixes in one call) → invio; `fonti_eu` (the European
sources' translation, `fontieu.traduzione`) like the round; `umore` by `umore.job` (the posts read by the model in a
tick, «umore dei social»); `documenti` (uso 6) by `documenti.job`: the documents read, the phase «SIMBOLO TIPO» of
the one being read.

Nothing here ever raises: a Redis that does not answer costs the panel, never the job."""

import functools
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

log = logging.getLogger(__name__)

PREFIX = "gpu:adesso:"
LAVORI = ("giro", "recupero", "ripasso", "podcast", "fonti_eu", "umore", "documenti")
# refreshed at every write; `documenti` (uso 6) writes once per document, which may take minutes
TTL_S = {"giro": 300, "recupero": 300, "ripasso": 300, "podcast": 1800, "fonti_eu": 300, "umore": 300,
         "documenti": 1800}


def _now() -> str:
    return datetime.now(UTC).isoformat()


async def _get(redis: Any, lavoro: str) -> dict[str, Any] | None:
    raw = await redis.get(PREFIX + lavoro)
    if not raw:
        return None
    try:
        v = json.loads(raw)
    except ValueError:
        return None
    return v if isinstance(v, dict) else None


async def _put(redis: Any, lavoro: str, rec: dict[str, Any]) -> None:
    await redis.set(PREFIX + lavoro, json.dumps(rec), ex=TTL_S[lavoro])


async def inizia(redis: Any, lavoro: str, *, totale: int | None = None, fase: str | None = None,
                 edizione: str | None = None) -> None:
    if redis is None:
        return
    try:
        now = _now()
        await _put(redis, lavoro, {"lavoro": lavoro, "iniziato_at": now, "aggiornato_at": now, "fatti": 0,
                                   "totale": totale, "fase": fase, "edizione": edizione})
    except Exception:
        log.debug("gpu adesso: %s not written", lavoro, exc_info=True)


async def avanza(redis: Any, lavoro: str, *, fatti: int | None = None, fase: str | None = None) -> None:
    if redis is None:
        return
    try:
        rec = await _get(redis, lavoro)
        if rec is None:
            return
        if fatti is not None:
            rec["fatti"] = fatti
        if fase is not None:
            rec["fase"] = fase
        rec["aggiornato_at"] = _now()
        await _put(redis, lavoro, rec)
    except Exception:
        log.debug("gpu adesso: %s not updated", lavoro, exc_info=True)


async def finisci(redis: Any, lavoro: str) -> None:
    if redis is None:
        return
    try:
        await redis.delete(PREFIX + lavoro)
    except Exception:
        log.debug("gpu adesso: %s not cleared", lavoro, exc_info=True)


async def leggi(redis: Any) -> list[dict[str, Any]]:
    """The records of the jobs running now, in LAVORI's order."""
    out = []
    for lavoro in LAVORI:
        try:
            rec = await _get(redis, lavoro)
        except Exception:
            log.debug("gpu adesso: %s not readable", lavoro, exc_info=True)
            rec = None
        if rec is not None:
            out.append(rec)
    return out


def seguito[T](fn: Callable[..., Awaitable[T]]) -> Callable[..., Awaitable[T]]:
    """The podcast's `genera(sm, redis, qs, http, ed, now, …)`: the record from the start (phase «fatti») to the end,
    whatever the outcome."""

    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> T:
        redis = args[1] if len(args) > 1 else kwargs.get("redis")
        ed = args[4] if len(args) > 4 else kwargs.get("ed")
        await inizia(redis, "podcast", fase="fatti", edizione=getattr(ed, "codice", None))
        try:
            return await fn(*args, **kwargs)
        finally:
            await finisci(redis, "podcast")

    return wrapper
