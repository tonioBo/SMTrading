"""The worker's «neurograph raccolta» job: the collected market data (`neurograph.raccolta`) sent to Neurograph.

Every CHECK_S: the Redis mirror of the setting is refreshed from the database (always, so a change reaches every
process within a pass even if the portal could not write the mirror). Then, only in the Rome night window
[NIGHT_FROM, NIGHT_TO) and with the export key, at most DAYS_PER_PASS UTC days of the stream are sent, oldest first.

Same contract as the nightly export (sender.py): POST {SMT_NEUROGRAPH_EXPORT_URL}/mercato/{AAAA-MM-GG}, Bearer key,
X-SMT-Export-Id smtrading:mercato:{day}:{version}, X-SMT-Rows, JSON Lines. One row per stream record:
{"id" (the stream id), "ts" (ISO UTC), "capacita", "fornitore", "classe", "chiave" (the request's arguments),
"dati" (the provider's result as SMTrading caches it, JSON; a data source's answer that is not JSON stays text)}.

A day is the UTC day of the stream id (Redis's own clock, which only grows): a day is sent once it ended more than
SETTLE ago, and then no record of it can appear any more. So a day is always sent whole, with version 1; after
Neurograph confirmed it (200/201) its records are deleted from the stream and the day is marked in `job_runs`
(JOB, "AAAA-MM-GG:1"). On a failure the records stay and the day is tried again at the next pass with the same version
(a 200 «già presente» when Neurograph had in fact stored it: still confirmed). If the records of a confirmed day are
still there (the delete failed) they are the same ones: sent again with the same version, confirmed, deleted.
A day over MAX_BODY (the tee keeps at most DAY_BUDGET per day, so only in a corner case) loses its largest records
until it fits: they are deleted with the day and counted («omessi»). No key = nothing sent (and the tee is off).
Nothing here places or changes an order.
"""

import asyncio
import json
import logging
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.common.config import get_settings
from smtrading.common.logsetup import register_secret
from smtrading.jobs.runs import run_job_once
from smtrading.neurograph import raccolta
from smtrading.neurograph.sender import CONFIRMED, MAX_BODY, _key, _post
from smtrading.risk.models import AppSetting

log = logging.getLogger("smtrading.neurograph")

JOB, KIND, VERSION = "neurograph mercato", "mercato", 1
NIGHT_FROM, NIGHT_TO = time(0, 40), time(7, 0)  # Rome
SETTLE = timedelta(minutes=10)  # a UTC day is sent only this long after it ended
DAYS_PER_PASS = 3
PAGE = 2000
DELETE_CHUNK = 1000
CHECK_S = 300
ROME = ZoneInfo("Europe/Rome")


async def load_setting(session: AsyncSession) -> dict[str, Any]:
    return raccolta.raccolta_dto(await session.scalar(
        select(AppSetting.value).where(AppSetting.key == raccolta.SETTINGS_KEY)))


def _s(v: Any) -> str:
    return v.decode() if isinstance(v, bytes) else str(v)


def _ms(t: datetime) -> int:
    return int(t.timestamp() * 1000)


def day_start(day: date) -> datetime:
    return datetime.combine(day, time(0), tzinfo=UTC)


def _json_or_text(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return text


def row_of(entry_id: Any, fields: dict) -> dict[str, Any]:
    f = {_s(k): _s(v) for k, v in fields.items()}
    return {"id": _s(entry_id), "ts": f.get("ts"), "capacita": f.get("capacita"),
            "fornitore": f.get("fornitore"), "classe": f.get("classe") or None,
            "chiave": _json_or_text(f.get("chiave", "")), "dati": _json_or_text(f.get("dati", ""))}


def fit(lines: list[bytes], limit: int = MAX_BODY) -> set[int]:
    """The indexes of the lines left out so that the rest (joined by newlines) fits in
    `limit` bytes: the largest first."""
    total = sum(len(x) for x in lines) + max(len(lines) - 1, 0)
    out: set[int] = set()
    for i in sorted(range(len(lines)), key=lambda i: len(lines[i]), reverse=True):
        if total <= limit:
            break
        out.add(i)
        total -= len(lines[i]) + 1
    return out


async def read_day(redis: Any, day: date) -> list[tuple[str, dict]]:
    """Every record of `day` (UTC, by stream id), in order."""
    start, end = _ms(day_start(day)), _ms(day_start(day + timedelta(days=1))) - 1
    out: list[tuple[str, dict]] = []
    lo = str(start)
    while True:
        page = await redis.xrange(raccolta.STREAM, lo, str(end), count=PAGE)
        out += [(_s(i), f) for i, f in page]
        if len(page) < PAGE:
            return out
        lo = "(" + _s(page[-1][0])


async def _delete(redis: Any, ids: list[str]) -> None:
    for i in range(0, len(ids), DELETE_CHUNK):
        await redis.xdel(raccolta.STREAM, *ids[i:i + DELETE_CHUNK])


async def _remember(redis: Any, result: dict) -> None:
    try:
        await redis.set(raccolta.LAST_SEND, json.dumps(result, separators=(",", ":")))
    except Exception:
        log.warning("raccolta: last send not recorded", exc_info=True)


async def refresh_mirror(sessionmaker: async_sessionmaker[AsyncSession], redis: Any,
                         settings=None) -> dict[str, Any]:
    settings = settings or get_settings()
    async with sessionmaker() as session:
        value = await load_setting(session)
    await raccolta.publish_mirror(redis, value, _key(settings) is not None)
    return value


async def send_day(redis: Any, http: httpx.AsyncClient, url: str, key: str, day: date,
                   sessionmaker: async_sessionmaker[AsyncSession], now: datetime) -> dict:
    entries = await read_day(redis, day)
    rows = [row_of(i, f) for i, f in entries]
    lines = [json.dumps(r, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
             for r in rows]
    left_out = fit(lines)
    body = b"\n".join(x for i, x in enumerate(lines) if i not in left_out)
    n = len(lines) - len(left_out)
    r = await _post(http, url, key, KIND, day, VERSION, body, n)
    result = {"at": now.isoformat(), "giorno": day.isoformat(), "versione": VERSION,
              "esito": r.status, "http": r.http_status, "righe": n, "omesse": len(left_out),
              "byte": len(body), "messaggio": r.message, "stop": r.stop}
    if r.status == CONFIRMED:
        await _delete(redis, [i for i, _ in entries])
        if left_out:
            await redis.hincrby(raccolta.SKIPPED, "omessi_file_pieno", len(left_out))
        async with sessionmaker() as session:
            await run_job_once(session, JOB, f"{day.isoformat()}:{VERSION}")
            await session.commit()
    level = logging.INFO if r.status == CONFIRMED else logging.WARNING
    log.log(level, "raccolta %s: %s (%s, %s rows, %s left out) %s", day, r.status,
            r.http_status, n, len(left_out), r.message)
    await _remember(redis, result)
    return result


async def run_raccolta(now: datetime, *, sessionmaker: async_sessionmaker[AsyncSession],
                       http: httpx.AsyncClient, redis: Any, settings=None) -> dict | None:
    """One pass (see the module doc): None outside the window or without a key, else
    {"sent": [results]}."""
    settings = settings or get_settings()
    try:
        await refresh_mirror(sessionmaker, redis, settings)
    except Exception:  # the mirror is refreshed again next pass
        log.warning("raccolta: setting mirror not refreshed", exc_info=True)
    key = _key(settings)
    local = now.astimezone(ROME)
    if key is None or not settings.neurograph_export_url \
            or not NIGHT_FROM <= local.time() < NIGHT_TO:
        return None
    register_secret(key)
    last_due = (now - SETTLE).astimezone(UTC).date()  # days before this one have ended
    out: dict[str, list] = {"sent": []}
    for _ in range(DAYS_PER_PASS):
        first = await redis.xrange(raccolta.STREAM, "-", "+", count=1)
        if not first:
            break
        day = raccolta.id_time(first[0][0]).date()
        if day >= last_due:
            break
        result = await send_day(redis, http, settings.neurograph_export_url, key, day,
                                sessionmaker, now)
        out["sent"].append(result)
        if result["esito"] != CONFIRMED:
            break  # the same oldest day would come again: the next pass
    return out


class NeurographRaccoltaJob:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], http: httpx.AsyncClient,
                 redis: Any, *, clock: Callable[[], datetime] = lambda: datetime.now(UTC),
                 check_s: float = CHECK_S, settings=None) -> None:
        self._sm, self._http, self._redis, self._clock = sessionmaker, http, redis, clock
        self._check_s, self._settings = check_s, settings

    async def tick(self) -> dict | None:
        try:
            return await run_raccolta(self._clock(), sessionmaker=self._sm, http=self._http,
                                      redis=self._redis, settings=self._settings)
        except Exception:
            log.exception("neurograph raccolta failed")
            return None

    async def run(self) -> None:
        from smtrading.worker.jobstate import job_tick
        while True:
            await self.tick()
            await job_tick()  # «Salute del sistema»: last pass
            await asyncio.sleep(self._check_s)
