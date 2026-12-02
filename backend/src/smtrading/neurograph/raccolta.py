"""«Raccolta»: the market data SMTrading already fetches, forwarded to Neurograph for its research.

Nothing is fetched for Neurograph: the market-data router (a fresh provider result, after its cache write: cache misses
only, one record per real provider call) and the free data sources (`datasources.base.DataSource._get`, capability
"fonti") hand a copy of what they just received to `tee_soon`, which returns at once. A background task appends it to
the Redis stream STREAM; the nightly job (`neurograph.raccolta_job`) sends the stream to Neurograph a UTC day at a
time (kind "mercato") and deletes what Neurograph confirmed. SMTrading calls Neurograph, never the reverse.

The setting is `app_settings["neurograph_raccolta"]` = {"on", "capacita", "fornitori_esclusi"} (default off). The
router runs in several processes without a database session, so the effective setting is mirrored in Redis (MIRROR):
written by the admin PUT and refreshed by the job at every pass; it is "on" only when the setting is on AND the export
key is set (no destination, no collection). `tee` reads the mirror at most every CACHE_S per process.

Never in the way of a data call: `tee_soon` does no I/O, every Redis call of the task has a short timeout, every error
is swallowed (logged at most every WARN_EVERY_S) and counted. Bounds: a payload over MAX_PAYLOAD characters is not kept
(counted), a UTC day keeps at most DAY_BUDGET bytes of payload (the rest counted, not kept: one day must fit in one
file), the stream is trimmed at MAXLEN entries, at most MAX_PENDING tasks wait at once. Empty results ("[]", "{}",
"null", "") are not kept. Secrets: the data sources' query parameters that name a key / token / secret / password are
dropped and their values masked in the payload; request headers (SEC's user agent) are never read.
"""

import asyncio
import json
import logging
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qsl

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.marketdata import serialization

log = logging.getLogger("smtrading.neurograph.raccolta")

SETTINGS_KEY = "neurograph_raccolta"
STREAM = "neurograph:raccolta"
MIRROR = "neurograph:raccolta:impostazioni"
SKIPPED = "neurograph:raccolta:scartati"  # hash: reason -> count
DAY_BYTES = "neurograph:raccolta:byte:"  # + YYYY-MM-DD (UTC): payload bytes kept that day
LAST_SEND = "neurograph:raccolta:ultimo_invio"  # JSON: the job's last send

# the router's capabilities (marketdata.types.Capability; "quote" through the router's cache path is only the extended
# quote: ordinary quotes take another path and are never forwarded) and the data sources
# "bars" is every timeframe above the minute; "bars1m" the 1-minute bars, off by default: the night job barre1m
# already sends Neurograph the Nasdaq-100 minutes and its years of backfill would fill the day's budget
CAPACITA = ("bars", "bars1m", "news", "fundamentals", "calendar", "fx", "quote", "search", "screener",
            "fonti")
DEFAULT_CAPACITA = ("bars", "news", "fundamentals", "calendar", "fx", "fonti")
MAX_PROVIDERS = 50

MAXLEN = 300_000
MAX_PAYLOAD = 1_000_000  # characters
DAY_BUDGET = 60 * 1024 * 1024  # under the 64 MB of one file (the rows' other fields)
DAY_BYTES_TTL_S = 8 * 86400
CACHE_S = 60.0
REDIS_TIMEOUT_S = 2.0
MAX_PENDING = 500
WARN_EVERY_S = 300.0
EMPTY = ("", "[]", "{}", "null")
_SECRET_HINTS = ("key", "token", "secret", "password", "passwd", "signature", "auth")
MASK = "••••"


# --- setting ------------------------------------------------------------------------------


def default() -> dict[str, Any]:
    return {"on": False, "capacita": list(DEFAULT_CAPACITA), "fornitori_esclusi": []}


def raccolta_dto(raw: Any) -> dict[str, Any]:
    """The stored setting with its defaults (a damaged value reads as the default)."""
    out = default()
    if not isinstance(raw, dict):
        return out
    if isinstance(raw.get("on"), bool):
        out["on"] = raw["on"]
    if isinstance(raw.get("capacita"), list):
        out["capacita"] = [c for c in CAPACITA if c in raw["capacita"]]
    if isinstance(raw.get("fornitori_esclusi"), list):
        out["fornitori_esclusi"] = sorted({p.strip().lower() for p in raw["fornitori_esclusi"]
                                           if isinstance(p, str) and p.strip()})[:MAX_PROVIDERS]
    return out


def _invalid(message: str) -> SMTError:
    return SMTError(ErrorCode.INVALID_ORDER, f"raccolta per Neurograph: {message}",
                    {"field": SETTINGS_KEY})


def clean_raccolta(body: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    """`current` with the fields of `body` that are present, validated."""
    out = raccolta_dto(current)
    if body.get("on") is not None:
        if not isinstance(body["on"], bool):
            raise _invalid("on deve essere vero o falso")
        out["on"] = body["on"]
    if body.get("capacita") is not None:
        caps = body["capacita"]
        if not isinstance(caps, list) or not all(isinstance(c, str) for c in caps):
            raise _invalid("capacita deve essere una lista di nomi")
        unknown = sorted(set(caps) - set(CAPACITA))
        if unknown:
            raise _invalid(f"capacità sconosciute: {', '.join(unknown)} "
                           f"(ammesse: {', '.join(CAPACITA)})")
        out["capacita"] = [c for c in CAPACITA if c in caps]
    if body.get("fornitori_esclusi") is not None:
        names = body["fornitori_esclusi"]
        if not isinstance(names, list) or not all(isinstance(p, str) for p in names):
            raise _invalid("fornitori_esclusi deve essere una lista di nomi")
        clean = sorted({p.strip().lower() for p in names if p.strip()})
        if len(clean) > MAX_PROVIDERS or any(len(p) > 64 for p in clean):
            raise _invalid(f"al massimo {MAX_PROVIDERS} fornitori, nomi di 64 caratteri al massimo")
        out["fornitori_esclusi"] = clean
    return out


def effective(value: dict[str, Any], key_set: bool) -> dict[str, Any]:
    """What the tee obeys: on only with the export key (no destination, no collection)."""
    v = raccolta_dto(value)
    return {**v, "on": v["on"] and key_set}


async def publish_mirror(redis: Any, value: dict[str, Any], key_set: bool) -> None:
    """Write the effective setting to Redis for every process's tee (this process at once)."""
    v = effective(value, key_set)
    await asyncio.wait_for(redis.set(MIRROR, json.dumps(v, separators=(",", ":"))),
                           REDIS_TIMEOUT_S)
    _cache.update(at=time.monotonic(), conf=v)


# --- the tee -------------------------------------------------------------------------------

_cache: dict[str, Any] = {"at": None, "conf": None}
_pending: set[asyncio.Task] = set()
_last_warn = [0.0]


def _reset() -> None:
    """Forget the cached setting (tests, and a process that just changed it)."""
    _cache.update(at=None, conf=None)


def _warn(msg: str, *args: Any) -> None:
    now = time.monotonic()
    if now - _last_warn[0] >= WARN_EVERY_S:
        _last_warn[0] = now
        log.warning(msg, *args)
    else:
        log.debug(msg, *args)


def _s(v: Any) -> str:
    return v.decode() if isinstance(v, bytes) else str(v)


def _fresh_conf() -> dict[str, Any] | None:
    at = _cache["at"]
    if at is not None and time.monotonic() - at < CACHE_S:
        return _cache["conf"]
    return None


async def _conf(redis: Any) -> dict[str, Any]:
    conf = _fresh_conf()
    if conf is not None:
        return conf
    try:
        raw = await asyncio.wait_for(redis.get(MIRROR), REDIS_TIMEOUT_S)
        conf = effective(json.loads(_s(raw)), True) if raw is not None else default()
    except Exception as e:  # noqa: BLE001  unreadable: off until the next read
        _warn("raccolta: setting unreadable (%s): off for now", type(e).__name__)
        conf = default()
    _cache.update(at=time.monotonic(), conf=conf)
    return conf


def capability_of(capability: Any, key_args: dict | None) -> str:
    """The setting's name for a router call: 1-minute bars are "bars1m"."""
    cap = str(capability)
    if cap == "bars" and isinstance(key_args, dict) and str(key_args.get("timeframe")) == "1m":
        return "bars1m"
    return cap


def _allowed(conf: dict[str, Any], capability: str, provider: str) -> bool:
    return (bool(conf.get("on")) and capability in conf.get("capacita", ())
            and provider.lower() not in conf.get("fornitori_esclusi", ()))


async def _count(redis: Any, reason: str) -> None:
    try:
        await asyncio.wait_for(redis.hincrby(SKIPPED, reason, 1), REDIS_TIMEOUT_S)
    except Exception:  # noqa: BLE001
        log.debug("raccolta: counter %s not updated", reason)


def key_text(key_args: dict) -> str:
    """The request's arguments as JSON (dates, enums, decimals and dataclasses as text)."""
    try:
        return serialization.dumps(key_args)
    except Exception:  # noqa: BLE001
        return json.dumps({str(k): repr(v) for k, v in key_args.items()}, sort_keys=True)


async def tee(redis: Any, capability: str, provider: str, asset_class: str | None,
              key_args: dict, payload_json: str) -> bool:
    """Append one fresh result to the stream when the setting allows it. True = kept. Never
    raises."""
    try:
        capability, provider = capability_of(capability, key_args), str(provider)
        if redis is None or not _allowed(await _conf(redis), capability, provider):
            return False
        if payload_json is None or (len(payload_json) <= 8 and payload_json.strip() in EMPTY):
            return False
        size = len(payload_json)
        if size > MAX_PAYLOAD:
            await _count(redis, "troppo_grandi")
            return False
        now = datetime.now(UTC)
        day_key = DAY_BYTES + now.date().isoformat()
        total = await asyncio.wait_for(redis.incrby(day_key, size), REDIS_TIMEOUT_S)
        if int(total) == size:
            await asyncio.wait_for(redis.expire(day_key, DAY_BYTES_TTL_S), REDIS_TIMEOUT_S)
        if int(total) > DAY_BUDGET:
            await asyncio.wait_for(redis.decrby(day_key, size), REDIS_TIMEOUT_S)
            await _count(redis, "oltre_tetto_giorno")
            return False
        fields = {"ts": now.isoformat(), "capacita": capability, "fornitore": provider,
                  "classe": str(asset_class) if asset_class is not None else "",
                  "chiave": key_text(key_args), "dati": payload_json}
        await asyncio.wait_for(redis.xadd(STREAM, fields, maxlen=MAXLEN, approximate=True),
                               REDIS_TIMEOUT_S)
        return True
    except Exception as e:  # noqa: BLE001  never in the way of a data call
        _warn("raccolta: record of %s/%s not kept (%s)", capability, provider, type(e).__name__)
        await _count(redis, "errori")
        return False


def _spawn(redis: Any, coro) -> None:
    if len(_pending) >= MAX_PENDING:
        coro.close()
        _warn("raccolta: %s records waiting, one dropped", len(_pending))
        task = asyncio.get_running_loop().create_task(_count(redis, "coda_piena"))
    else:
        task = asyncio.get_running_loop().create_task(coro)
    _pending.add(task)
    task.add_done_callback(_pending.discard)


def tee_soon(redis: Any, capability: Any, provider: str, asset_class: Any, key_args: dict,
             payload_json: str) -> None:
    """`tee` in a background task: returns at once, never raises. With the cached setting
    saying no, not even a task."""
    try:
        if redis is None:
            return
        conf = _fresh_conf()
        if conf is not None and not _allowed(conf, capability_of(capability, key_args),
                                             str(provider)):
            return
        _spawn(redis, tee(redis, str(capability), str(provider),
                          str(asset_class) if asset_class is not None else None,
                          key_args, payload_json))
    except Exception as e:  # noqa: BLE001
        _warn("raccolta: tee not scheduled (%s)", type(e).__name__)


# --- the data sources ----------------------------------------------------------------------


def is_secret_param(name: str) -> bool:
    n = name.lower()
    return any(h in n for h in _SECRET_HINTS)


def source_request(url: str, params: dict | None) -> tuple[dict, list[str]]:
    """(the request as forwarded: the URL without its query, the query parameters without
    the secret ones, the secret values to mask in the answer)."""
    base, _, query = str(url).partition("?")
    pairs = [(str(k), v) for k, v in parse_qsl(query, keep_blank_values=True)]
    pairs += [(str(k), v) for k, v in (params or {}).items()]
    kept, secrets = {}, []
    for k, v in pairs:
        if is_secret_param(k):
            if v not in (None, ""):
                secrets.append(str(v))
        else:
            kept[k] = v if isinstance(v, (str, int, float, bool)) or v is None else str(v)
    return {"url": base, "params": kept}, secrets


def _mask(text: str, secrets: list[str]) -> str:
    for s in sorted(secrets, key=len, reverse=True):
        if len(s) >= 4 and s in text:
            text = text.replace(s, MASK)
    return text


async def _tee_source(redis: Any, source: str, url: str, params: dict | None,
                      response: Any) -> bool:
    try:
        if not _allowed(await _conf(redis), "fonti", source):
            return False
        if len(response.content) > MAX_PAYLOAD:
            await _count(redis, "troppo_grandi")
            return False
        key_args, secrets = source_request(url, params)
        return await tee(redis, "fonti", source, None, key_args, _mask(response.text, secrets))
    except Exception as e:  # noqa: BLE001
        _warn("raccolta: answer of %s not kept (%s)", source, type(e).__name__)
        await _count(redis, "errori")
        return False


def tee_source_soon(redis: Any, source: str, url: str, params: dict | None,
                    response: Any) -> None:
    """A data source's successful answer (`DataSource._get`), in a background task: the
    secret query parameters dropped, their values masked in the body. Never raises."""
    try:
        if redis is None:
            return
        conf = _fresh_conf()
        if conf is not None and not _allowed(conf, "fonti", source):
            return
        _spawn(redis, _tee_source(redis, source, url, params, response))
    except Exception as e:  # noqa: BLE001
        _warn("raccolta: tee not scheduled (%s)", type(e).__name__)


# --- status --------------------------------------------------------------------------------


def id_time(entry_id: Any) -> datetime:
    """The UTC time of a stream entry id ("<ms>-<seq>")."""
    return datetime.fromtimestamp(int(_s(entry_id).split("-")[0]) / 1000, UTC)


async def status(redis: Any, now: datetime | None = None) -> dict[str, Any]:
    """What the «Neurograph» page shows: the stream's length and oldest record, today's
    bytes, the records not kept by reason, the job's last send, the mirror."""
    now = now or datetime.now(UTC)
    length = int(await redis.xlen(STREAM) or 0)
    first = await redis.xrange(STREAM, "-", "+", count=1)
    oldest = id_time(first[0][0]).isoformat() if first else None
    today = await redis.get(DAY_BYTES + now.date().isoformat())
    skipped = {_s(k): int(v) for k, v in (await redis.hgetall(SKIPPED) or {}).items()}
    last = await redis.get(LAST_SEND)
    mirror = await redis.get(MIRROR)
    return {"righe_in_attesa": length, "piu_vecchia": oldest,
            "byte_oggi": int(today) if today is not None else 0, "tetto_giorno": DAY_BUDGET,
            "scartati": skipped, "ultimo_invio": json.loads(_s(last)) if last else None,
            "attiva": bool(json.loads(_s(mirror)).get("on")) if mirror else False}
