"""What the portal shows of the price history («Salute del sistema»): the space of the three tables, the rows written
today, the backfill per kind (`sospesi`: rows of instruments taken out of the catalog before they were done, apart from
the to-do and the percentage) and its targets (years of daily bars, days of minutes, the feed of the US bars), the
evening refresh, the writers of each process and the job's last pass; and of the kept data (`storico.dati`, `dati`):
per kind its rows, space and last write, the rows written today, the macro backfill and the collector's last steps."""

import json
import logging
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.common.config import get_settings
from smtrading.storico import backfill, dati_jobs, jobs, runtime, writer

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
# `paused`: a row not done whose instrument is no longer active (the catalog's liquidity check, `instruments.liquidity`,
# or the admin): the pass skips it (`backfill.due_rows`), so it is neither to do nor stuck; reactivated, it resumes
_BACKFILL = """
SELECT b.kind, b.status, (b.status <> 'done' AND NOT COALESCE(i.active, false)) AS paused, count(*) AS n,
       COALESCE(sum(b.bars), 0)::bigint AS bars, COALESCE(sum(b.calls), 0)::bigint AS calls,
       min(b.cursor_ts) AS cursor, min(b.target_ts) AS target, count(*) FILTER (WHERE b.note IS NOT NULL) AS notes
FROM price_backfill b LEFT JOIN instruments i ON i.symbol = b.symbol GROUP BY 1, 2, 3
"""


# kind of the kept data -> (table, the column of its last write)
DATI_TABLES = {"notizie": ("news_items", "first_seen_at"), "macro": ("macro_observations", "updated_at"),
               "sentimento": ("sentiment_points", "updated_at"), "previsioni": ("prediction_quotes", "updated_at"),
               "eventi": ("calendar_events", "updated_at")}
EXACT_BELOW = 200_000  # rows: counted exactly below, estimated above (pg_class.reltuples)


async def _dati(session: AsyncSession) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for kind, (table, col) in DATI_TABLES.items():
        r = (await session.execute(text(
            f"SELECT pg_total_relation_size('{table}')::bigint AS byte, "
            f"(SELECT GREATEST(reltuples, 0)::bigint FROM pg_class WHERE oid = '{table}'::regclass) AS stima, "
            f"(SELECT max({col}) FROM {table}) AS ultima"))).one()
        rows = int(r.stima or 0)
        if rows < EXACT_BELOW:
            rows = int(await session.scalar(text(f"SELECT count(*) FROM {table}")) or 0)
        out[kind] = {"righe": rows, "byte": int(r.byte or 0),
                     "ultima_scrittura": r.ultima.isoformat() if r.ultima else None}
    return out


async def _macro_backfill(session: AsyncSession) -> dict[str, Any]:
    rows = (await session.execute(text(
        "SELECT status, count(*) AS n, COALESCE(sum(rows), 0)::bigint AS righe FROM macro_backfill GROUP BY status"
    ))).all()
    n = {r.status: int(r.n) for r in rows}
    total = len(dati_jobs.backfill_items())
    done, failed = n.get("done", 0), n.get("error", 0)
    return {"voci": total, "fatte": done, "in_errore": failed, "da_fare": max(total - done - failed, 0),
            "righe": sum(int(r.righe) for r in rows)}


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
        k: {"simboli": 0, "fatti": 0, "da_fare": 0, "errori": 0, "sospesi": 0, "candele": 0, "chiamate": 0, "con_nota": 0,
            "fino_a": None, "obiettivo": None} for k in ("1d", "1m")}
    for r in (await session.execute(text(_BACKFILL))).all():
        k = kinds[r.kind]
        k["simboli"] += r.n
        k["candele"] += int(r.bars)
        k["chiamate"] += int(r.calls)
        k["con_nota"] += int(r.notes)
        k["sospesi" if r.paused else "fatti" if r.status == "done" else "errori" if r.status == "error"
          else "da_fare"] += r.n
        if r.status == "pending" and not r.paused and r.cursor is not None:
            k["fino_a"] = min(filter(None, [k["fino_a"], r.cursor.isoformat()]))
        if r.target is not None:
            k["obiettivo"] = min(filter(None, [k["obiettivo"], r.target.isoformat()]))
    for k in kinds.values():
        counted = k["simboli"] - k["sospesi"]
        k["percentuale"] = round(100 * k["fatti"] / counted, 1) if counted else None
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
        "dati": {"tipi": await _dati(session), "righe_oggi": dict.fromkeys(DATI_TABLES, 0),
                 "recupero_macro": await _macro_backfill(session), "lavoro": None},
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
            out["dati"]["righe_oggi"] = {k: counts.get(k, 0) for k in DATI_TABLES}
            keys = sorted([_s(k) async for k in redis.scan_iter(match=runtime.STATS_KEY + "*")])
            for k in keys:
                stats = await _redis_json(redis, k)
                if stats:
                    out["scrittura"].append(stats)
        except Exception:
            log.debug("storico status: Redis unreadable", exc_info=True)
        out["ultima_passata"] = await _redis_json(redis, jobs.STATE_KEY)
        out["dati"]["lavoro"] = await _redis_json(redis, dati_jobs.STATE_KEY)
    return out
