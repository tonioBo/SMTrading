"""The worker's «neurograph raccolta» job: the collected market data (`neurograph.raccolta`) sent to Sestante in parts.

Every CHECK_S, at any hour: the Redis mirror of the setting is refreshed from the database (always, so a change reaches
every process within a pass even if the portal could not write the mirror). Then, with the export key and the setting
on, the stream is sent: no cap on the data, so the stream is kept small by sending continuously.

A pass reads the stream in id order, up to the last id present when it started, and cuts it into parts: consecutive
records of one UTC day (the day of the stream id: Redis's own clock, which only grows), up to PART_BYTES of body each
(a single record bigger than that is a part on its own). Contract (agreed with Sestante):

    POST {SMT_NEUROGRAPH_EXPORT_URL}/mercato/{AAAA-MM-GG}
    Authorization: Bearer <key>     Content-Type: application/x-ndjson
    X-SMT-Export-Id: smtrading:mercato:{day}:{part}     X-SMT-Rows: <n>

`part` = the milliseconds of the part's first stream id followed by its sequence number on 3 digits ("1764633600123-0"
-> "1764633600123000"; a sequence of 1000 or more counts as 999: the rare collision is harmless, see below). Sestante
keeps each part apart (mercato/{day}/{part}.jsonl): the same part again with the same or fewer rows is 200 «già
presente», with more rows it replaces the stored one. A part sent again can only grow (records are appended in id
order), so a retry is always safe. 201 new, 200 present or replaced, 400 bad, 401/403 key.

One row per record: {"id" (the stream id), "ts" (ISO UTC), "capacita", "fornitore", "classe", "chiave" (the request's
arguments), "dati" (the provider's result as SMTrading caches it, JSON; a data source's answer that is not JSON stays
text)}. After a 200/201 exactly the records of that part are deleted from the stream; on any other answer they stay,
the rest of that day waits for the next pass (other days go on), and an unreachable Sestante or a refused key ends the
pass. Status for the page in Redis: the last part sent (LAST_SEND) and the parts and bytes sent per UTC day (SENT_DAY).
No key or setting off = nothing sent. Nothing here places or changes an order.

S2 (Matteo 15/12, Sestante posta 53-56): every pass first keeps the stream under 4 GB, moving the newest records
beyond it to disk (`raccolta_disco`, also with the sending off or Sestante unreachable); the stream is sent first, then
the parts on disk in arrival order, same request. Every part carries the queue's state as headers
(`raccolta_disco.HEADERS`: X-SMT-Coda-Redis-Byte, X-SMT-Coda-Disco-Pezzi, X-SMT-Coda-Disco-Giorni, X-SMT-Coda-Avviso).
"""

import asyncio
import json
import logging
from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.common.config import get_settings
from smtrading.common.logsetup import register_secret
from smtrading.flow import pulses
from smtrading.neurograph import raccolta
from smtrading.neurograph.indirizzo import risolvi
from smtrading.neurograph.sender import CONFIRMED, _key, _post
from smtrading.risk.models import AppSetting

log = logging.getLogger("smtrading.neurograph")

KIND = "mercato"
PART_BYTES = 48 * 1024 * 1024
PAGE = 2000
CHECK_S = 300
SENT_DAY_TTL_S = 8 * 86400


async def load_setting(session: AsyncSession) -> dict[str, Any]:
    return raccolta.raccolta_dto(await session.scalar(
        select(AppSetting.value).where(AppSetting.key == raccolta.SETTINGS_KEY)))


def _s(v: Any) -> str:
    return v.decode() if isinstance(v, bytes) else str(v)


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


def part_of(entry_id: str) -> str:
    """The part name of a part starting at `entry_id`: its milliseconds and its sequence on
    3 digits (a sequence over 999 counts as 999)."""
    ms, _, seq = entry_id.partition("-")
    return f"{int(ms)}{min(int(seq or 0), 999):03d}"


def day_of(entry_id: str) -> date:
    return raccolta.id_time(entry_id).date()


class _Part:
    def __init__(self, day: date, first: str) -> None:
        self.day, self.first = day, first
        self.ids: list[str] = []
        self.lines: list[bytes] = []
        self.size = 0

    def fits(self, line: bytes) -> bool:
        return not self.lines or self.size + 1 + len(line) <= PART_BYTES

    def add(self, entry_id: str, line: bytes) -> None:
        self.size += len(line) + (1 if self.lines else 0)
        self.ids.append(entry_id)
        self.lines.append(line)


async def _remember(redis: Any, result: dict, ok: bool, now: datetime) -> None:
    try:
        await redis.set(raccolta.LAST_SEND, json.dumps(result, separators=(",", ":")))
        if ok:
            key = raccolta.SENT_DAY + now.astimezone(UTC).date().isoformat()
            await redis.hincrby(key, "parti", 1)
            await redis.hincrby(key, "byte", result["byte"])
            await redis.expire(key, SENT_DAY_TTL_S)
    except Exception:
        log.warning("raccolta: send status not recorded", exc_info=True)


async def send_part(redis: Any, http: httpx.AsyncClient, url: str, key: str, part: _Part,
                    now: datetime, headers: dict[str, str] | None = None) -> dict:
    return await _send(redis, http, url, key, part.day, part_of(part.first), b"\n".join(part.lines),
                       len(part.lines), now, headers, part.ids)


async def _send(redis: Any, http: httpx.AsyncClient, url: str, key: str, day: date, name: str, body: bytes,
                rows: int, now: datetime, headers: dict[str, str] | None, ids: list[str] | None) -> dict:
    """POST one part (of the stream: `ids` deleted once confirmed; of the disk: `ids` None)."""
    r = await _post(http, url, key, KIND, day, name, body, rows, extra_headers=headers)
    ok = r.status == CONFIRMED
    await pulses.add(redis, pulses.NG_SEND, KIND, ok=ok)  # Prezzi → Sestante on the river
    if ok and ids:
        await redis.xdel(raccolta.STREAM, *ids)
    result = {"at": now.isoformat(), "giorno": day.isoformat(), "parte": name,
              "esito": r.status, "http": r.http_status, "righe": rows,
              "byte": len(body), "messaggio": r.message, "stop": r.stop, "da_disco": ids is None}
    log.log(logging.INFO if ok else logging.WARNING, "raccolta %s part %s%s: %s (%s, %s rows) %s",
            day, name, " (disk)" if ids is None else "", r.status, r.http_status, rows, r.message)
    await _remember(redis, result, ok, now)
    return result


async def send_disk(redis: Any, http: httpx.AsyncClient, url: str, key: str, now: datetime,
                    headers: dict[str, str] | None, out: dict[str, list], sessionmaker: Any = None) -> None:
    """The parts on disk, in arrival order: a confirmed one is deleted; an unreachable Sestante or a refused key
    ends the pass; another failure leaves that file for the next pass and goes on. A file refused for good (a 4xx
    that does not end the pass) is recorded, and alerted after an hour (`raccolta_disco.note_answer`, M6)."""
    from smtrading.neurograph import raccolta_disco

    for f in raccolta_disco.disk_parts(raccolta_disco.coda_dir()):
        parsed = raccolta_disco.parse_name(f.name)
        if parsed is None:
            continue
        name, day = parsed
        try:
            body = await asyncio.to_thread(f.read_bytes)
        except OSError:
            log.warning("raccolta: disk part %s not readable", f.name, exc_info=True)
            continue
        result = await _send(redis, http, url, key, day, name, body, body.count(b"\n") + 1, now, headers, None)
        out["sent"].append(result)
        http_status = result["http"] or 0
        if result["esito"] == CONFIRMED or (not result["stop"] and 400 <= http_status < 500):
            await raccolta_disco.note_answer(
                redis, f.name, now, None if result["esito"] == CONFIRMED else f"{http_status}: {result['messaggio']}",
                sessionmaker=sessionmaker)
        if result["esito"] == CONFIRMED:
            try:
                await asyncio.to_thread(f.unlink)
            except OSError:  # sent again next pass: Sestante keeps one copy (same rows = already present)
                log.warning("raccolta: disk part %s sent but not deleted", f.name, exc_info=True)
        elif result["stop"]:
            return


async def refresh_mirror(sessionmaker: async_sessionmaker[AsyncSession], redis: Any,
                         settings=None) -> dict[str, Any]:
    settings = settings or get_settings()
    async with sessionmaker() as session:
        value = await load_setting(session)
    await raccolta.publish_mirror(redis, value, _key(settings) is not None)
    return value


async def run_raccolta(now: datetime, *, sessionmaker: async_sessionmaker[AsyncSession],
                       http: httpx.AsyncClient, redis: Any, settings=None) -> dict | None:
    """One pass (see the module doc): None without a key or with the setting off, else
    {"sent": [one result per part]}."""
    from smtrading.neurograph import raccolta_disco

    settings = settings or get_settings()
    value = None
    try:
        value = await refresh_mirror(sessionmaker, redis, settings)
    except Exception:  # the mirror is refreshed again next pass
        log.warning("raccolta: setting mirror not refreshed", exc_info=True)
    stato = None
    try:  # S2: the stream under its cap first, whatever the sending does
        stato = await raccolta_disco.gestisci_coda(redis, now, sessionmaker=sessionmaker)
    except Exception:
        log.warning("raccolta: queue not checked", exc_info=True)
    headers = raccolta_disco.headers_of(stato)
    key = _key(settings)
    if key is None or not (value or {}).get("on"):
        return None
    url = (await risolvi(sessionmaker, settings=settings)).dati
    if not url:
        return None
    register_secret(key)
    out: dict[str, list] = {"sent": []}
    last = await redis.xrevrange(raccolta.STREAM, "+", "-", count=1)
    if not last:
        await send_disk(redis, http, url, key, now, headers, out, sessionmaker)
        return out
    end = _s(last[0][0])
    held: set[date] = set()  # days with a failed part: their later records wait for the next pass
    part: _Part | None = None
    lo = "-"

    async def flush(p: _Part) -> bool:
        """Send `p`; False = the pass ends."""
        result = await send_part(redis, http, url, key, p, now, headers)
        out["sent"].append(result)
        if result["esito"] != CONFIRMED:
            held.add(p.day)
            return not result["stop"]
        return True

    while True:
        page = await redis.xrange(raccolta.STREAM, lo, end, count=PAGE)
        for raw_id, fields in page:
            entry_id = _s(raw_id)
            day = day_of(entry_id)
            if day in held:
                continue
            line = json.dumps(row_of(entry_id, fields), ensure_ascii=False,
                              separators=(",", ":")).encode("utf-8")
            if part is not None and (part.day != day or not part.fits(line)):
                done, part = part, None
                if not await flush(done):
                    return out
                if day in held:
                    continue
            if part is None:
                part = _Part(day, entry_id)
            part.add(entry_id, line)
        if len(page) < PAGE:
            break
        lo = "(" + _s(page[-1][0])
    if part is not None and not await flush(part):
        return out
    await send_disk(redis, http, url, key, now, headers, out, sessionmaker)  # the stream first, then the disk
    return out


class NeurographRaccoltaJob:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], http: httpx.AsyncClient,
                 redis: Any, *, clock: Callable[[], datetime] = lambda: datetime.now(UTC),
                 check_s: float = CHECK_S, settings=None) -> None:
        self._sm, self._http, self._redis, self._clock = sessionmaker, http, redis, clock
        self._check_s, self._settings = check_s, settings
        self._info: dict[str, Any] = {}

    def info(self) -> dict[str, Any]:
        """The queue with the last pass («Salute del sistema»: `avviso` makes the row «attenzione»)."""
        return dict(self._info)

    async def tick(self) -> dict | None:
        try:
            return await run_raccolta(self._clock(), sessionmaker=self._sm, http=self._http,
                                      redis=self._redis, settings=self._settings)
        except Exception:
            log.exception("neurograph raccolta failed")
            return None
        finally:
            await self._read_info()

    async def _read_info(self) -> None:
        from smtrading.neurograph import raccolta_disco
        try:
            stato = await raccolta_disco.read_stato(self._redis) or {}
        except Exception:  # noqa: BLE001  shown again next pass
            stato = {}
        info = {k: stato.get(k) for k in ("coda_redis_byte", "disco_pezzi", "disco_byte", "disco_libero_byte")
                if k in stato}
        avvisi = list(stato.get("avviso_motivi") or []) if stato.get("avviso") else []
        if stato.get("avviso") and not avvisi:
            avvisi.append("coda per il Sestante: avviso")
        try:  # M6: disk parts refused for over an hour
            refused = await raccolta_disco.refused_avviso(self._redis, self._clock())
        except Exception:  # noqa: BLE001  shown again next pass
            refused = None
        if refused:
            avvisi.append(refused)
        if avvisi:
            info["avviso"] = "; ".join(avvisi)
        if stato.get("disco_fermo"):  # M2: «problema» while records beyond the cap are lost
            info["errore"] = next((m for m in stato.get("avviso_motivi") or [] if "si perdono" in m),
                                  "coda per il Sestante: disco quasi pieno, record persi")
        if stato.get("persi"):
            info["persi"] = stato["persi"]
        self._info = info

    async def run(self) -> None:
        from smtrading.worker.jobstate import job_tick
        while True:
            await self.tick()
            await job_tick(self._info)  # «Salute del sistema»: last pass, with the queue
            await asyncio.sleep(self._check_s)
