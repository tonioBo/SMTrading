"""S2 (Matteo 15/12, agreed with Sestante in posta 53-56: «modo 1»): the queue of the «raccolta» never grows Redis past
REDIS_CAP_BYTES and never loses a record.

- Up to REDIS_CAP_BYTES (4 GB, MEMORY USAGE of the stream) the queue is the Redis stream, as before.
- Over it, at every pass of the job (`raccolta_job`, every 5 minutes, also with Sestante unreachable or the sending
  off), the newest records beyond the cap (at most SPILL_MAX_BYTES a pass) move to disk: one file per part, cut like
  the parts sent (consecutive records of one UTC day, up to PART_BYTES), named `<part>-<AAAA-MM-GG>.jsonl` (the part
  name of its first record: the names sort in arrival order), each line the row Sestante receives. A file is written
  as `.partial`, flushed, renamed; only then are its records deleted from the stream.
- The folder is CODA_DIR (env SMT_RACCOLTA_CODA_DIR, compose: the named volume `raccolta_coda` of the worker at
  /raccolta-coda: it survives a deploy and lives on Docker's own disk, the one of the database, which is the free
  space worth watching). Without a usable folder nothing is deleted from Redis (avviso).
- When Sestante takes the data, the stream is sent first, then the files in name order, the same request as a part
  of the stream (`raccolta_job.send_part`); a confirmed file is deleted, another stays for the next pass (Sestante
  accepts late and out-of-order parts and does not duplicate them).
- Avviso (in the state, on the job's pass in «Salute del sistema», and one Telegram message per new reason): the
  queue (Redis + disk) over AVVISO_BYTES (2 GB), the free space of the folder under MIN_FREE_BYTES (50 GB: nothing
  is ever deleted for it, the spill goes on), the folder not usable while the stream is over the cap.
- M2 (Matteo 16/12): with the folder's free space under STOP_FREE_BYTES (20 GB, the database's disk) nothing more is
  written to disk; the newest records beyond REDIS_CAP_BYTES are then deleted from Redis (`drop_newest`: the same
  records the spill would move, so the oldest, waiting longest, stay and go first). Lost records are counted per UTC
  day in LOST_KEY (`stato.persi`), a critical Telegram message goes on entering that state and one on leaving it, the
  job's row is «problema» while it lasts, X-SMT-Coda-Avviso is 1. Over 20 GB the spill resumes by itself.
- The state (`stato`) is kept in Redis (STATO_KEY) for the portal and carried by every part sent, as headers
  (HEADERS). Nothing here places or changes an order.
"""

import asyncio
import json
import logging
import os
import shutil
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from smtrading.neurograph import raccolta

log = logging.getLogger("smtrading.neurograph.raccolta")

GB = 1024**3
REDIS_CAP_BYTES = 4 * GB
AVVISO_BYTES = 2 * GB
MIN_FREE_BYTES = 50 * GB
# M2 (Matteo 16/12): under STOP_FREE_BYTES free the queue stops writing to disk; the newest records beyond the cap are
# then deleted from Redis (lost: counted per UTC day in LOST_KEY, critical alert on entering and a message on leaving)
STOP_FREE_BYTES = 20 * GB
LOST_KEY = "neurograph:raccolta:coda_persi"  # hash: UTC day -> records lost
STOP_KEY = "neurograph:raccolta:coda_ferma"  # "1" while the disk is under STOP_FREE_BYTES
SPILL_MAX_BYTES = 64 * 1024 * 1024  # revisione 16/12 (M3): a bounded pass; the queue grows ~7 MB in 5 minutes
DEFAULT_DIR = "/raccolta-coda"
SUFFIX = ".jsonl"
PARTIAL = ".partial"
STATO_KEY = "neurograph:raccolta:coda"  # JSON: the last `stato`
ALERTED_KEY = "neurograph:raccolta:coda_avvisata"  # JSON: the reasons already alerted
# revisione 16/12 (M6): the disk parts Sestante refuses for good (a 4xx that does not end the pass), JSON
# {file: {"dal": first refusal ISO, "motivo": last answer, "avvisato": bool}}; alerted once past REFUSED_ALERT_S
REFUSED_KEY = "neurograph:raccolta:coda_rifiutati"
REFUSED_ALERT_S = 3600
MAX_DAYS_HEADER = 100
# the state carried by every part sent to Sestante (header -> field of `stato`)
HEADERS = {"X-SMT-Coda-Redis-Byte": "coda_redis_byte", "X-SMT-Coda-Disco-Pezzi": "disco_pezzi",
           "X-SMT-Coda-Disco-Giorni": "disco_giorni", "X-SMT-Coda-Avviso": "avviso"}
OVER, LOW_SPACE, NO_DIR, STOPPED = "oltre_soglia", "poco_spazio", "disco_non_disponibile", "disco_fermo"


def coda_dir() -> Path:
    return Path(os.environ.get("SMT_RACCOLTA_CODA_DIR") or DEFAULT_DIR)


def _free_bytes(path: Path) -> int:
    return shutil.disk_usage(path).free


def _days(lost: dict[str, int]) -> str:
    return ", ".join(f"{day}: {n}" for day, n in sorted(lost.items()))


def _gb(n: int) -> str:
    return f"{n / GB:.1f}".replace(".", ",")


async def redis_bytes(redis: Any) -> int:
    """The stream's memory in Redis (MEMORY USAGE, sampled: an estimate); 0 when it does not exist."""
    return int(await redis.memory_usage(raccolta.STREAM) or 0)


def disk_parts(d: Path) -> list[Path]:
    """The parts on disk, in arrival order."""
    try:
        return sorted(p for p in d.iterdir() if p.name.endswith(SUFFIX))
    except OSError:
        return []


def part_file(day: date, part: str) -> str:
    return f"{part}-{day.isoformat()}{SUFFIX}"


def parse_name(name: str) -> tuple[str, date] | None:
    """(part, day) of a file name, None when it is not a part."""
    if not name.endswith(SUFFIX):
        return None
    part, _, day = name.removesuffix(SUFFIX).partition("-")
    try:
        return part, date.fromisoformat(day)
    except ValueError:
        return None


def _write(d: Path, name: str, body: bytes) -> None:
    tmp = d / (name + PARTIAL)
    try:
        with tmp.open("wb") as f:
            f.write(body)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, d / name)
    except BaseException:  # revisione 16/12 (M1): no `.partial` left holding the space (its records stay in Redis)
        tmp.unlink(missing_ok=True)
        raise


def _build(picked: list[tuple[str, dict]]) -> list[tuple[str, list[str], bytes]]:
    """(file name, ids, body) of the parts of `picked` (oldest first): pure CPU, run in a thread (M3)."""
    from smtrading.neurograph import raccolta_job as rj

    parts: list[rj._Part] = []
    for entry_id, fields in picked:
        line = json.dumps(rj.row_of(entry_id, fields), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        day = rj.day_of(entry_id)
        if not parts or parts[-1].day != day or not parts[-1].fits(line):
            parts.append(rj._Part(day, entry_id))
        parts[-1].add(entry_id, line)
    return [(part_file(p.day, rj.part_of(p.first)), p.ids, b"\n".join(p.lines)) for p in parts]


async def _pick(redis: Any, excess: int) -> list[tuple[str, dict]]:
    """The newest records of the stream, about `excess` bytes (at most SPILL_MAX_BYTES), oldest first."""
    from smtrading.neurograph import raccolta_job as rj

    picked: list[tuple[str, dict]] = []
    size, hi = 0, "+"
    goal = min(excess, SPILL_MAX_BYTES)
    while size < goal:
        page = await redis.xrevrange(raccolta.STREAM, hi, "-", count=rj.PAGE)
        if not page:
            break
        for raw_id, fields in page:
            picked.append((rj._s(raw_id), fields))
            size += sum(len(k) + len(v) for k, v in fields.items())
            if size >= goal:
                break
        hi = "(" + rj._s(page[-1][0])
    picked.reverse()
    return picked


async def drop_newest(redis: Any, excess: int) -> dict[str, int]:
    """M2: delete the newest records beyond the cap (the disk is too full to keep them); returns {UTC day: n}.
    The same records the spill would move to disk: the oldest, waiting longest, stay and are sent first."""
    from smtrading.neurograph import raccolta_job as rj

    picked = await _pick(redis, excess)
    lost: dict[str, int] = {}
    for i in range(0, len(picked), rj.PAGE):
        chunk = [e for e, _ in picked[i:i + rj.PAGE]]
        await redis.xdel(raccolta.STREAM, *chunk)
        for e in chunk:
            day = rj.day_of(e).isoformat()
            lost[day] = lost.get(day, 0) + 1
    for day, n in lost.items():
        await redis.hincrby(LOST_KEY, day, n)
    if lost:
        log.error("raccolta: %d records of the queue lost (disk under %s GB free, Redis over %s GB): %s",
                  len(picked), _gb(STOP_FREE_BYTES), _gb(REDIS_CAP_BYTES), lost)
    return lost


async def spill(redis: Any, d: Path, excess: int) -> int:
    """Move the newest records of the stream, about `excess` bytes (at most SPILL_MAX_BYTES), to disk; returns the
    files written. A file is complete on disk before its records leave the stream."""

    picked = await _pick(redis, excess)
    size = sum(len(k) + len(v) for _, f in picked for k, v in f.items())
    parts = await asyncio.to_thread(_build, picked)  # off the worker's loop (revisione 16/12, M3)
    for name, ids, body in parts:
        await asyncio.to_thread(_write, d, name, body)
        await redis.xdel(raccolta.STREAM, *ids)
    if parts:
        log.warning("raccolta: %d records (%d bytes) of the queue moved to disk in %d parts (Redis over %s GB)",
                    len(picked), size, len(parts), _gb(REDIS_CAP_BYTES))
    return len(parts)


def _disk_state(d: Path) -> dict[str, Any]:
    files = disk_parts(d)
    days, size = set(), 0
    for f in files:
        parsed = parse_name(f.name)
        if parsed:
            days.add(parsed[1].isoformat())
        try:
            size += f.stat().st_size
        except OSError:
            pass
    free = None
    try:
        if d.is_dir():
            free = _free_bytes(d)
    except OSError:
        free = None
    return {"disco_pezzi": len(files), "disco_byte": size, "disco_giorni": sorted(days), "disco_libero_byte": free}


async def _alert(sessionmaker: Any, text: str, level: str = "warning") -> None:
    from smtrading.telegram.outbox import enqueue

    async with sessionmaker() as session:
        await enqueue(session, source="system:sorv", category="system", level=level, text=text[:3800])
        await session.commit()


async def gestisci_coda(redis: Any, now: datetime, *, sessionmaker: Any) -> dict[str, Any]:
    """One pass: spill over the cap, then the state (stored in STATO_KEY), the avviso and its alert. Never raises
    past a Redis read of the stream size."""
    d = coda_dir()
    usable = d.is_dir() and os.access(d, os.W_OK)
    motivi: dict[str, str] = {}
    try:
        free_now = _free_bytes(d) if usable else None
    except OSError:
        free_now = None
    stop = free_now is not None and free_now < STOP_FREE_BYTES  # M2: no more writing to disk
    lost_now: dict[str, int] = {}
    in_redis = await redis_bytes(redis)
    if in_redis > REDIS_CAP_BYTES:
        if stop:
            try:
                lost_now = await drop_newest(redis, in_redis - REDIS_CAP_BYTES)
            except Exception:
                log.warning("raccolta: queue over the cap not trimmed", exc_info=True)
            in_redis = await redis_bytes(redis)
        elif usable:
            try:
                await spill(redis, d, in_redis - REDIS_CAP_BYTES)
            except Exception as e:
                log.warning("raccolta: queue not moved to disk", exc_info=True)
                motivi[NO_DIR] = f"coda su disco non disponibile ({type(e).__name__}): resta in Redis"
            in_redis = await redis_bytes(redis)
        else:
            motivi[NO_DIR] = f"coda su disco non disponibile ({d}): oltre {_gb(REDIS_CAP_BYTES)} GB resta in Redis"
    stato: dict[str, Any] = {"at": now.astimezone(UTC).isoformat(), "coda_redis_byte": in_redis,
                             **_disk_state(d)}
    total = in_redis + stato["disco_byte"]
    if total > AVVISO_BYTES:
        motivi[OVER] = (f"coda per il Sestante oltre {_gb(AVVISO_BYTES)} GB ({_gb(total)} GB: Redis "
                        f"{_gb(in_redis)}, disco {_gb(stato['disco_byte'])} in {stato['disco_pezzi']} pezzi)")
    free = stato["disco_libero_byte"]
    try:
        lost_all = {raccolta._s(k): int(v) for k, v in (await redis.hgetall(LOST_KEY) or {}).items()}
    except Exception:  # noqa: BLE001  shown again next pass
        lost_all = {}
    stato.update(disco_fermo=stop, persi=lost_all, persi_ora=sum(lost_now.values()))
    if stop:
        motivi[STOPPED] = (f"spazio libero sul disco sotto {_gb(STOP_FREE_BYTES)} GB ({_gb(free_now)} GB): la coda "
                           f"non scrive più su disco e oltre {_gb(REDIS_CAP_BYTES)} GB in Redis i record nuovi si "
                           f"perdono" + (f" (persi finora: {_days(lost_all)})" if lost_all else ""))
    elif free is not None and free < MIN_FREE_BYTES:
        motivi[LOW_SPACE] = (f"spazio libero sul disco della coda sotto {_gb(MIN_FREE_BYTES)} GB ({_gb(free)} GB): "
                             "nulla viene cancellato")
    stato.update(avviso=bool(motivi), avviso_motivi=list(motivi.values()))
    try:
        await redis.set(STATO_KEY, json.dumps(stato, separators=(",", ":")))
        raw = await redis.get(ALERTED_KEY)
        before = set(json.loads(raccolta._s(raw))) if raw else set()
        new = set(motivi) - before - {STOPPED}
        if new:  # a new reason (one already alerted and still true says nothing more)
            await _alert(sessionmaker, "📦 Raccolta per il Sestante: " + "; ".join(
                v for k, v in motivi.items() if k != STOPPED))
        await redis.set(ALERTED_KEY, json.dumps(sorted(motivi)))
        was_stopped = bool(await redis.get(STOP_KEY))
        if stop and not was_stopped:  # M2: once on entering, once on leaving
            await redis.set(STOP_KEY, "1")
            await _alert(sessionmaker, "🚨 Raccolta per il Sestante: " + motivi[STOPPED], level="critical")
        elif not stop and was_stopped:
            await redis.delete(STOP_KEY)
            await _alert(sessionmaker, f"📦 Raccolta per il Sestante: spazio libero sopra {_gb(STOP_FREE_BYTES)} GB, "
                                       "la coda su disco è ripresa" + (f" (persi in tutto: {_days(lost_all)})"
                                                                       if lost_all else ""))
    except Exception:
        log.warning("raccolta: queue state or alert not recorded", exc_info=True)
    return stato


async def _refused(redis: Any) -> dict[str, dict]:
    raw = await redis.get(REFUSED_KEY)
    try:
        value = json.loads(raccolta._s(raw)) if raw else {}
    except ValueError:
        value = {}
    return value if isinstance(value, dict) else {}


async def note_answer(redis: Any, name: str, now: datetime, refused: str | None, *, sessionmaker: Any) -> None:
    """Revisione 16/12 (M6): the answer to the disk part `name`: `refused` (the reason) when Sestante refused it for
    good, None when it was taken. A file refused for over REFUSED_ALERT_S is alerted once (Telegram) and shown in
    the job's row; the tries go on at the same rhythm. Never raises."""
    try:
        seen = await _refused(redis)
        if refused is None:
            if name not in seen:
                return
            seen.pop(name)
        else:
            entry = seen.setdefault(name, {"dal": now.astimezone(UTC).isoformat(), "avvisato": False})
            entry["motivo"] = refused[:200]
            since = datetime.fromisoformat(entry["dal"])
            if not entry.get("avvisato") and (now - since).total_seconds() >= REFUSED_ALERT_S:
                await _alert(sessionmaker, f"📦 Raccolta per il Sestante: il pezzo su disco {name} è rifiutato da "
                                           f"oltre un'ora ({entry['motivo']}); resta su disco e si riprova a ogni giro")
                entry["avvisato"] = True
        await redis.set(REFUSED_KEY, json.dumps(seen, separators=(",", ":")))
    except Exception:
        log.warning("raccolta: refusal of disk part %s not recorded", name, exc_info=True)


async def refused_avviso(redis: Any, now: datetime) -> str | None:
    """The disk parts refused for over REFUSED_ALERT_S and still on disk, as an `avviso` (None when none)."""
    seen = await _refused(redis)
    present = {p.name for p in disk_parts(coda_dir())}
    old = sorted(n for n, e in seen.items() if n in present
                 and (now - datetime.fromisoformat(e["dal"])).total_seconds() >= REFUSED_ALERT_S)
    if not old:
        return None
    return (f"{len(old)} pezzi su disco rifiutati dal Sestante da oltre un'ora: " + ", ".join(old[:5])
            + f" ({seen[old[0]].get('motivo')})")


async def read_stato(redis: Any) -> dict[str, Any] | None:
    raw = await redis.get(STATO_KEY)
    try:
        return json.loads(raccolta._s(raw)) if raw else None
    except ValueError:
        return None


def headers_of(stato: dict[str, Any] | None) -> dict[str, str]:
    """The state as the headers of a part sent to Sestante (empty without a state)."""
    if not stato:
        return {}
    days = stato.get("disco_giorni") or []
    return {"X-SMT-Coda-Redis-Byte": str(int(stato.get("coda_redis_byte") or 0)),
            "X-SMT-Coda-Disco-Pezzi": str(int(stato.get("disco_pezzi") or 0)),
            "X-SMT-Coda-Disco-Giorni": ",".join(days[:MAX_DAYS_HEADER]),
            "X-SMT-Coda-Avviso": "1" if stato.get("avviso") else "0"}
