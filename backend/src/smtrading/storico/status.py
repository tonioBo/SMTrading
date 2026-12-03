"""What the portal shows of the price history («Salute del sistema»): the space of the three tables, the rows written
today, the backfill per kind and its targets (years of daily bars, days of minutes, the feed of the US bars), the
evening refresh, the writers of each process and the job's last pass."""

import json
import logging
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.common.config import get_settings
from smtrading.storico import backfill, jobs, runtime, writer

log = logging.getLogger("smtrading.storico")

TABLES = ("price_ticks", "bars_1m", "bars_1d")
_SPACE = """
SELECT p.relname AS tabella,
       COALESCE(sum(pg_total_relation_size(c.oid)), 0)::bigint AS byte,
       COALESCE(sum(GREATEST(c.reltuples, 0)), 0)::bigint AS righe_stimate,
       count(c.oid) AS partizioni
FROM pg_class p LEFT JOIN pg_inherits i ON i.inhparent = p.oid LEFT JOIN pg_class c ON c.oid = i.inhrelid
WHERE p.relname IN ('price_ticks', 'bars_1m', 'bars_1d') AND p.relkind = 'p'
GROUP BY p.relname
"""
_BACKFILL = """
SELECT kind, status, count(*) AS n, COALESCE(sum(bars), 0)::bigint AS bars, COALESCE(sum(calls), 0)::bigint AS calls,
       min(cursor_ts) AS cursor, min(target_ts) AS target, count(*) FILTER (WHERE note IS NOT NULL) AS notes
FROM price_backfill GROUP BY kind, status
"""


def _s(v: Any) -> str:
    return v.decode() if isinstance(v, bytes) else str(v)


async def _redis_json(redis: Any, key: str) -> Any:
    try:
        raw = await redis.get(key)
        return json.loads(_s(raw)) if raw else None
    except Exception:  # noqa: BLE001
        return None


async def storico_status(session: AsyncSession, redis: Any = None, now: datetime | None = None, *,
                         settings: Any = None) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    settings = settings or get_settings()
    space = {t: {"byte": 0, "righe_stimate": 0, "partizioni": 0} for t in TABLES}
    for r in (await session.execute(text(_SPACE))).all():
        space[r.tabella] = {"byte": int(r.byte), "righe_stimate": int(r.righe_stimate), "partizioni": int(r.partizioni)}
    kinds: dict[str, dict[str, Any]] = {
        k: {"simboli": 0, "fatti": 0, "da_fare": 0, "errori": 0, "candele": 0, "chiamate": 0, "con_nota": 0,
            "fino_a": None, "obiettivo": None} for k in ("1d", "1m")}
    for r in (await session.execute(text(_BACKFILL))).all():
        k = kinds[r.kind]
        k["simboli"] += r.n
        k["candele"] += int(r.bars)
        k["chiamate"] += int(r.calls)
        k["con_nota"] += int(r.notes)
        k["fatti" if r.status == "done" else "errori" if r.status == "error" else "da_fare"] += r.n
        if r.status == "pending" and r.cursor is not None:
            k["fino_a"] = min(filter(None, [k["fino_a"], r.cursor.isoformat()]))
        if r.target is not None:
            k["obiettivo"] = min(filter(None, [k["obiettivo"], r.target.isoformat()]))
    for k in kinds.values():
        k["percentuale"] = round(100 * k["fatti"] / k["simboli"], 1) if k["simboli"] else None
    today_rome = now.astimezone(ZoneInfo("Europe/Rome"))
    refreshed = await session.scalar(text(
        "SELECT count(*) FILTER (WHERE refreshed_on >= :d) FROM price_backfill WHERE kind = '1d'"),
        {"d": jobs.refresh_day(today_rome)})
    out: dict[str, Any] = {
        "attivo": bool(getattr(settings, "storico_prezzi", True)),
        "spazio": space,
        "byte_totali": sum(v["byte"] for v in space.values()),
        "recupero": kinds,
        "aggiornamento_serale": {"giorno": jobs.refresh_day(today_rome).isoformat(),
                                 "aggiornati": int(refreshed or 0), "simboli": kinds["1d"]["simboli"]},
        "righe_oggi": {"prezzi": 0, "1m": 0, "1d": 0},
        "scrittura": [],
        "ultima_passata": None,
        "obiettivi": {"anni_1d": backfill.YEARS_1D, "giorni_1m": backfill.DAYS_1M,
                      "giorni_1m_seguiti": backfill.DAYS_1M_TRACKED,
                      "flusso": str(getattr(settings, "storico_feed", "sip") or "sip").lower()},
    }
    if redis is not None:
        try:
            day = await redis.hgetall(writer.DAY_KEY + now.date().isoformat()) or {}
            counts = {_s(k): int(v) for k, v in day.items()}
            out["righe_oggi"] = {"prezzi": counts.get("ticks", 0), "1m": counts.get("1m", 0),
                                 "1d": counts.get("1d", 0)}
            keys = sorted([_s(k) async for k in redis.scan_iter(match=runtime.STATS_KEY + "*")])
            for k in keys:
                stats = await _redis_json(redis, k)
                if stats:
                    out["scrittura"].append(stats)
        except Exception:
            log.debug("storico status: Redis unreadable", exc_info=True)
        out["ultima_passata"] = await _redis_json(redis, jobs.STATE_KEY)
    return out
