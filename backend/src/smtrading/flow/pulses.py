"""Per-minute totals of the high-volume flows of the «Fiume dei flussi», kept in Redis.

Some flows happen thousands of times an hour (a connector's call, a write of the price history, a bar read back
from it): one event each would crowd every other event out of the river's windows and summaries. They are counted
instead: `add` increments, in the hash of the current minute (`KEY` + minute number since the epoch), the field of
what happened (a JSON list: the kind, its own values, the outcome) by `n`. Every process writes its own increments
(HINCRBY is atomic); each minute's hash expires after KEEP (the replay reaches back 24 h).

`read` gives the totals of the whole minutes that ENDED in `since < end <= until`, one `Pulse` per (minute, field):
a minute is read once it is over, so the live river shows a minute's totals up to a minute late, and a time cursor
never sees the same minute twice with two different counts. Redis errors never block the flow they count (fail
open) and a window that cannot be read is empty (the river shows the rest)."""

import asyncio
import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime

log = logging.getLogger(__name__)

KEY = "flow:pulse:"
KEEP_S = 26 * 3600
MINUTE_S = 60
REDIS_TIMEOUT_S = 2.0
OK, ERROR = "ok", "error"
# the kinds counted (their values; flow.events draws each)
CONN = "conn"  # (connector, what it gave): <connector> → Prezzi / Fonti dati
STORICO_W = "storico_w"  # ("flush" | "prezzi" | "candele"): Prezzi → Storico prezzi
STORICO_D = "storico_d"  # (origin px | ds, kind notizie | macro | …): Prezzi / Fonti dati → Storico, the kept data
STORICO_R = "storico_r"  # (bar kind): Storico prezzi → Prezzi, bars answered from the price history
NG_SEND = "ng_send"  # (file kind: barre1m | portafoglio | mercato): → Sestante
NG_POSTA = "ng_posta"  # (posta | guida | prova): Portale → Sestante, the mailbox, the guide, a connection test
PC_TASK = "pc_task"  # (who: goals | protection): Sorveglianza → Paperclip, a task opened for an agent
PC_READ = "pc_read"  # (what: costs): Paperclip → Database, the reader's writes
TV_READ = "tv_read"  # (screen): Database / Prezzi → Schermo TV, a TV reading a screen
TWIN_BARS = "twin_bars"  # () | ("ricerca",): Prezzi → Gemelli (or → Ricerca notturna, its test portfolios), the closed
# daily bars read (n = titles)
LAB_TRIAL_BARS = "lab_trial_bars"  # (): Prezzi → Prove del Laboratorio, the bars the lab trials read (n = titles)
LIQUIDITY = "liquidity"  # (): Prezzi → Database, the catalog's monthly liquidity check (n = measured)
NEWS_LLM = "news_llm"  # (nuove | recupero | ripasso): Modello locale (GPU) → Storico, news classified by the local model
GPU_TURNO = "gpu_turno"  # (job): a request's turn on the GPU (newsllm.regista), granted or given up: <its input> →
# Regista della scheda → Modello locale (GPU) → <its output>
RICERCA_ORD = "ricerca_ord"  # (): Ricerca notturna → Motore ordini, the orders of its hidden test portfolios
READ_CHUNK = 240  # minutes per pipeline

_default = None  # the process's Redis (`install`), for writers that hold none


def install(redis) -> None:
    """The Redis `add` uses when its caller passes none (set by the api, the worker and the automatic rules)."""
    global _default
    _default = redis


@dataclass(frozen=True)
class Pulse:
    minute: int  # minutes since the epoch (its start)
    end: datetime  # the minute's end: the pulse's time
    kind: str
    values: tuple[str, ...]
    outcome: str
    n: int


def _minute(t: datetime) -> int:
    return int(t.timestamp()) // MINUTE_S


def field(kind: str, values: tuple | list, ok: bool) -> str:
    return json.dumps([kind, *[str(v) for v in values], OK if ok else ERROR], ensure_ascii=False,
                      separators=(",", ":"))


async def add(redis, kind: str, *values, ok: bool = True, n: int = 1, now: datetime | None = None) -> None:
    """Count `n` of `kind` (with its `values`, e.g. the connector and what it gave) in the current minute."""
    redis = redis if redis is not None else _default
    if redis is None or n <= 0:
        return
    key = KEY + str(_minute(now or datetime.now(UTC)))
    try:
        pipe = redis.pipeline(transaction=False)
        pipe.hincrby(key, field(kind, values, ok), n)
        pipe.expire(key, KEEP_S)
        await asyncio.wait_for(pipe.execute(), REDIS_TIMEOUT_S)
    except Exception:  # noqa: BLE001  a pulse on the river only
        log.debug("flow: %s not counted", kind)


def _s(v) -> str:
    return v.decode() if isinstance(v, bytes) else str(v)


async def read(redis, since: datetime, until: datetime, *, kinds: set[str] | None = None) -> list[Pulse]:
    """The totals of the minutes ending in `since < end <= until` (of `kinds` only, when given), oldest first."""
    if redis is None:
        return []
    first = _minute(since)  # its end (first + 1) * 60 > since
    if (first + 1) * MINUTE_S <= since.timestamp():
        first += 1
    last = int(until.timestamp()) // MINUTE_S - 1  # its end <= until
    first = max(first, last - KEEP_S // MINUTE_S)
    out: list[Pulse] = []
    try:
        for lo in range(first, last + 1, READ_CHUNK):
            minutes = list(range(lo, min(lo + READ_CHUNK, last + 1)))
            pipe = redis.pipeline(transaction=False)
            for m in minutes:
                pipe.hgetall(KEY + str(m))
            for m, h in zip(minutes, await pipe.execute(), strict=True):
                end = datetime.fromtimestamp((m + 1) * MINUTE_S, UTC)
                for raw, n in sorted((h or {}).items(), key=lambda kv: _s(kv[0])):
                    try:
                        parts = json.loads(_s(raw))
                        count = int(_s(n))
                    except (ValueError, TypeError):
                        continue
                    if not isinstance(parts, list) or len(parts) < 2 or count <= 0:
                        continue
                    if kinds is not None and parts[0] not in kinds:
                        continue
                    out.append(Pulse(m, end, str(parts[0]), tuple(str(p) for p in parts[1:-1]),
                                     ERROR if parts[-1] == ERROR else OK, count))
    except Exception:
        log.warning("flow: per-minute totals unreadable", exc_info=True)
        return []
    return out


async def counted(redis, kind: str) -> list[tuple]:
    """Every total of `kind` still kept, summed over the minutes: [(*values, outcome, n)], sorted (checks, tests)."""
    sums: dict[tuple, int] = {}
    async for key in redis.scan_iter(match=KEY + "*"):
        for raw, n in (await redis.hgetall(key)).items():
            parts = json.loads(_s(raw))
            if parts[0] == kind:
                k = tuple(parts[1:])
                sums[k] = sums.get(k, 0) + int(_s(n))
    return sorted((*k, n) for k, n in sums.items())


async def clear(redis) -> None:
    """Forget every total (tests)."""
    keys = [k async for k in redis.scan_iter(match=KEY + "*")]
    if keys:
        await redis.delete(*keys)
