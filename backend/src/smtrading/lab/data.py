"""The data a lab job gives the cage: Parquet files of the declared sets, cut to the period and
the universe, each row with ``known_at`` (UTC) = when SMTrading could have known it. The cage
cuts on ``known_at`` for the look-ahead check, so these rules decide what «the past» is:

- daily bars: the day itself; minute bars and ticks: their time; news: ``published_at``;
- macro: end of the period + 1 day (daily series), 7 days (weekly), 30 days (anything slower),
  because the database has no publication date;
- sentiment: the day + 1; prediction quotes: the hour + 1 hour;
- events: the expected values (forecast, previous) at ``first_seen_at`` if earlier than the
  day before the event, else the day before; the actual value at the event's time (or day);
- the nightly snapshot (``lab.snapshot``): fundamentals at ``collected_at``, Sestante's
  answers at ``answered_at`` (the rows of a failed call are not given);
- the news classified by the local model (``notizie_classificate``, smtrading.newsllm): when SMTrading could
  have read it, ``max(published_at, first_seen_at)`` + 15 minutes (the round's period), the same for the news
  classified later by the backfill (the reading depends on the headline only, and the model knows nothing after
  its training: owner-approved spec of 08/12); only the current version (prompt + model), only the readings that
  succeeded, for the universe's symbols (verified, or the provider's tags) and the market-wide news (the model named no company).

The heavy sets (minute bars, ticks) are streamed from the database in chunks of
:data:`CHUNK_ROWS` into one Parquet per symbol, ``data/<set>/<symbol>.parquet`` (the cage reads
them one symbol at a time); the files written are measured as they grow and the job is refused
over :data:`MAX_BYTES`. The light sets are one Parquet each, ``data/<set>.parquet``; their rows
are counted before anything is fetched (daily bars up to :data:`MAX_ROWS`, every other light
set up to :data:`MAX_LIGHT_ROWS`) and their frames are built off the event loop."""

import asyncio
import calendar
import json
import shutil
from collections.abc import Iterable
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.lab.declaration import Declaration
from smtrading.newsllm.rules import final_grave

MAX_ROWS = 80_000_000  # daily bars, built in memory (counted up front)
MAX_LIGHT_ROWS = 5_000_000  # every other light set (news, macro, ...), each counted up front
MAX_BYTES = 30 * 2**30  # every file written, heavy sets included
CHUNK_ROWS = 100_000
HEAVY = ("bars_1m", "ticks")
_TS = pa.timestamp("us", tz="UTC")
_F = pa.float64()
_HEAVY_SQL = {
    "bars_1m": (("SELECT symbol, ts, open, high, low, close, volume FROM bars_1m "
                 "WHERE symbol = :s AND ts >= :a AND ts < :b AND provider <> 'ticks' "
                 "ORDER BY ts"), timedelta(minutes=1)),
    "ticks": (("SELECT symbol, ts, bid, ask, last, volume FROM price_ticks WHERE symbol = :s "
               "AND ts >= :a AND ts < :b ORDER BY ts"), timedelta(0)),
}
_HEAVY_SCHEMA = {
    "bars_1m": pa.schema([("symbol", pa.string()), ("ts", _TS), ("open", _F), ("high", _F),
                          ("low", _F), ("close", _F), ("volume", _F), ("known_at", _TS)]),
    "ticks": pa.schema([("symbol", pa.string()), ("ts", _TS), ("bid", _F), ("ask", _F),
                        ("last", _F), ("volume", _F), ("known_at", _TS)]),
}
_LAG = {"giornaliera": 1, "settimanale": 7}


def _utc(d: date, t: time = time(0)) -> datetime:
    return datetime.combine(d, t, tzinfo=UTC)


def bar_known_at(day: date) -> datetime:
    return _utc(day, time(23))


def _period_end(obs: date, period: str | None, freq: str | None) -> date:
    p = (period or "").strip()
    try:
        if len(p) == 10:
            return date.fromisoformat(p)
        if len(p) == 7 and p[4] == "-" and p[5:].isdigit():
            y, m = int(p[:4]), int(p[5:])
            return date(y, m, calendar.monthrange(y, m)[1])
        if len(p) == 7 and p[5] == "Q":
            y, q = int(p[:4]), int(p[6])
            m = 3 * q
            return date(y, m, calendar.monthrange(y, m)[1])
        if len(p) == 4 and p.isdigit():
            return date(int(p), 12, 31)
    except ValueError:
        pass
    if freq == "mensile":
        return date(obs.year, obs.month, calendar.monthrange(obs.year, obs.month)[1])
    return obs


NEWS_CLASS_LAG = timedelta(minutes=15)


def news_class_known_at(published_at: datetime, first_seen_at: datetime | None) -> datetime:
    """When a news item's classification could have been known: published (or first seen, when later) + 15 min."""
    base = published_at if first_seen_at is None else max(published_at, first_seen_at)
    return base + NEWS_CLASS_LAG


def macro_known_at(obs: date, period: str | None, freq: str | None) -> datetime:
    end = _period_end(obs, period, freq)
    return _utc(end + timedelta(days=_LAG.get(freq or "", 30)))


def sentiment_known_at(day: date) -> datetime:
    return _utc(day + timedelta(days=1))


def prediction_known_at(hour: datetime) -> datetime:
    return hour + timedelta(hours=1)


def event_known_at(when: datetime | None, day: date, first_seen: datetime | None
                   ) -> tuple[datetime, datetime]:
    """(when the expected values were known, when the actual value was known)."""
    actual = when or _utc(day, time(23))
    before = actual - timedelta(days=1)
    preview = first_seen if first_seen is not None and first_seen < before else before
    return preview, actual


def heavy_file(symbol: str) -> str:
    """The file of one symbol in a heavy set's folder (the cage's ``smt_lab.data.heavy_file``)."""
    return quote(symbol, safe="") + ".parquet"


def _too_big(data: Path, size: int) -> SMTError:
    shutil.rmtree(data, ignore_errors=True)
    return SMTError(ErrorCode.INVALID_ORDER,
                    f"dati troppo grandi: oltre {size // 2**20:,} MiB (massimo "
                    f"{MAX_BYTES // 2**20:,}). Restringi universo, periodo o insiemi."
                    .replace(",", "."), {"field": "sets"})


def check_caps(counts: dict[str, int]) -> None:
    """Daily bars up to MAX_ROWS, every other light set up to MAX_LIGHT_ROWS each."""
    over = {k: v for k, v in counts.items()
            if v > (MAX_ROWS if k == "bars_1d" else MAX_LIGHT_ROWS)}
    if over:
        detail = ", ".join(
            f"{k} {v:,} (massimo {MAX_ROWS if k == 'bars_1d' else MAX_LIGHT_ROWS:,})"
            for k, v in over.items())
        raise SMTError(ErrorCode.INVALID_ORDER,
                       f"dati troppo grandi: {detail} righe. Restringi universo, periodo o "
                       "insiemi.".replace(",", "."), {"field": "sets", "counts": counts})


def _num(v: Any) -> Any:
    return float(v) if isinstance(v, Decimal) else v


async def _count(session: AsyncSession, sql: str, params: dict) -> int:
    return int((await session.execute(text(sql), params)).scalar() or 0)


# the WHERE of each light set's query in build_job_data (keep them in step)
_NEWS_WHERE = ("FROM news_items WHERE published_at >= :a AND published_at < :b "
               "AND symbols && CAST(:u AS varchar[])")
_MACRO_WHERE = ("FROM macro_observations WHERE upper(series) = ANY(CAST(:s AS varchar[])) "
                "AND obs_date <= :db")
_SENTIMENT_WHERE = "FROM sentiment_points WHERE day >= :da AND day <= :db"
_PREDICTIONS_WHERE = "FROM prediction_quotes WHERE hour >= :a AND hour < :b"
_EVENTS_WHERE = ("FROM calendar_events WHERE event_date >= :da AND event_date <= :db "
                 "AND (symbol IS NULL OR symbol = ANY(:u))")
_FUND_DAILY_WHERE = ("FROM fundamentals_snapshots WHERE symbol = ANY(:u) AND day >= :da "
                     "AND day <= :db")
_SESTANTE_WHERE = ("FROM sestante_snapshots WHERE symbol = ANY(:u) AND day >= :da AND day <= :db "
                   "AND status = 'ok' AND answered_at IS NOT NULL")
_NEWSCLASS_WHERE = ("FROM news_classifications c JOIN news_items n ON n.id = c.news_id "
                    "WHERE c.version = :v AND c.esito = 'ok' AND n.published_at >= :a AND n.published_at < :b "
                    "AND (c.simbolo = ANY(:u) OR n.symbols && CAST(:u AS varchar[]) OR c.simbolo_modello IS NULL)")
_LIGHT_WHERE = {"news": _NEWS_WHERE, "notizie_classificate": _NEWSCLASS_WHERE, "macro": _MACRO_WHERE, "sentiment": _SENTIMENT_WHERE,
                "predictions": _PREDICTIONS_WHERE, "events": _EVENTS_WHERE,
                "fundamentals_daily": _FUND_DAILY_WHERE, "sestante": _SESTANTE_WHERE}


def _params(decl: Declaration, start: date, end: date, version: str = "") -> dict:
    return {"u": decl.universe, "a": _utc(start), "b": _utc(end + timedelta(days=1)),
            "da": start, "db": end, "s": [s.upper() for s in decl.macro_series], "v": version}


async def _version(session: AsyncSession, decl: Declaration) -> str:
    """The local model's current version (only read when the set is declared)."""
    if "notizie_classificate" not in decl.sets:
        return ""
    from smtrading.newsllm.settings import current_version

    return await current_version(session)


async def count_rows(session: AsyncSession, decl: Declaration, start: date, end: date
                     ) -> dict[str, int]:
    """Rows of every light set declared (built in memory); the heavy sets are streamed and
    capped by bytes instead."""
    p = _params(decl, start, end, await _version(session, decl))
    counts = {"bars_1d": await _count(
        session, "SELECT count(*) FROM bars_1d WHERE symbol = ANY(:u) AND day >= :da "
                 "AND day <= :db", p)}
    for name, where in _LIGHT_WHERE.items():
        if name in decl.sets:
            counts[name] = await _count(session, f"SELECT count(*) {where}", p)
    return counts


def _event_rows(rows: list[dict]) -> list[dict]:
    """Each event as one row «previsto» (expected values) and, once out, one «uscito»."""
    out = []
    for r in rows:
        preview, actual = event_known_at(r["event_time"], r["event_date"], r["first_seen_at"])
        base = {k: r[k] for k in ("id", "kind", "symbol", "currency", "title", "event_time",
                                  "event_date", "importance")}
        out.append({**base, "stage": "previsto", "actual": None, "forecast": r["forecast"],
                    "previous": r["previous"], "known_at": preview})
        if r["actual"] is not None:
            out.append({**base, "stage": "uscito", "actual": r["actual"],
                        "forecast": r["forecast"], "previous": r["previous"],
                        "known_at": actual})
    return out


def _write_frames(frames: dict[str, pd.DataFrame], data: Path) -> None:
    for name, df in frames.items():
        df.to_parquet(data / f"{name}.parquet", index=False)


def _frame(rows: Iterable[dict]) -> pd.DataFrame:
    df = pd.DataFrame([{k: _num(v) for k, v in r.items()} for r in rows])
    return df


async def _rows(session: AsyncSession, sql: str, params: dict) -> list[dict]:
    return [dict(r._mapping) for r in (await session.execute(text(sql), params)).all()]


async def build_job_data(session: AsyncSession, decl: Declaration, start: date, end: date,
                         job_dir: Path) -> dict[str, int]:
    """Writes ``job_dir/data/<set>.parquet`` (heavy sets: ``job_dir/data/<set>/<symbol>.parquet``)
    and returns the rows per set. Refuses before fetching over :data:`MAX_ROWS` daily bars or
    :data:`MAX_LIGHT_ROWS` rows of another light set, and as soon as the files pass it over
    :data:`MAX_BYTES`; a refused job leaves no data folder."""
    check_caps(await count_rows(session, decl, start, end))
    p = _params(decl, start, end, await _version(session, decl))
    a, b = p["a"], p["b"]
    frames: dict[str, pd.DataFrame] = {}
    rows = await _rows(session, "SELECT DISTINCT ON (symbol, day) symbol, day, open, high, low, "
                                "close, volume FROM bars_1d WHERE symbol = ANY(:u) AND day >= :da "
                                "AND day <= :db AND provider <> 'ticks' ORDER BY symbol, day, ts",
                       p)
    frames["bars_1d"] = await asyncio.to_thread(
        _frame, ({**r, "known_at": bar_known_at(r["day"])} for r in rows))
    if "news" in decl.sets:
        rows = await _rows(session, "SELECT published_at, title, source, provider, symbols, tone, "
                                    "language, country " + _NEWS_WHERE + " ORDER BY published_at", p)
        frames["news"] = await asyncio.to_thread(
            _frame, ({**r, "symbols": list(r["symbols"] or []), "known_at": r["published_at"]}
                     for r in rows))
    if "notizie_classificate" in decl.sets:
        rows = await _rows(session, "SELECT n.published_at, n.title, n.source, n.provider, n.symbols, c.simbolo, "
                                    "c.simbolo_modello, c.tipo, c.direzione, c.importanza, c.grave_modello, "
                                    "c.grave_regola, c.motivo, c.version AS versione, n.first_seen_at "
                           + _NEWSCLASS_WHERE + " ORDER BY n.published_at, c.id", p)
        frames["notizie_classificate"] = await asyncio.to_thread(_frame, (
            {**{k: v for k, v in r.items() if k not in ("first_seen_at", "motivo", "versione")},
             "symbols": list(r["symbols"] or []),
             "grave": final_grave(r["title"], grave_modello=bool(r["grave_modello"]),
                                  grave_regola=bool(r["grave_regola"])),
             "motivo": r["motivo"], "versione": r["versione"],
             "known_at": news_class_known_at(r["published_at"], r["first_seen_at"])} for r in rows))
    if "macro" in decl.sets:
        rows = await _rows(session, "SELECT source, series, obs_date, period, frequency, value, "
                                    "unit " + _MACRO_WHERE + " ORDER BY series, obs_date", p)
        frames["macro"] = await asyncio.to_thread(_frame, ({**r, "known_at": macro_known_at(
            r["obs_date"], r["period"], r["frequency"])} for r in rows))
    if "sentiment" in decl.sets:
        rows = await _rows(session, "SELECT source, series, day, value, label "
                           + _SENTIMENT_WHERE + " ORDER BY series, day", p)
        frames["sentiment"] = await asyncio.to_thread(
            _frame, ({**r, "known_at": sentiment_known_at(r["day"])} for r in rows))
    if "predictions" in decl.sets:
        rows = await _rows(session, "SELECT source, topic, hour, question, event, outcome, "
                                    "probability_pct, volume_24h " + _PREDICTIONS_WHERE
                           + " ORDER BY hour", p)
        frames["predictions"] = await asyncio.to_thread(
            _frame, ({**r, "known_at": prediction_known_at(r["hour"])} for r in rows))
    if "events" in decl.sets:
        rows = await _rows(session, "SELECT id, kind, symbol, currency, title, event_time, "
                                    "event_date, importance, actual, forecast, previous, "
                                    "first_seen_at " + _EVENTS_WHERE
                           + " ORDER BY event_date, id", p)
        frames["events"] = await asyncio.to_thread(lambda r=rows: _frame(_event_rows(r)))
    if "fundamentals_daily" in decl.sets:
        rows = await _rows(session, "SELECT symbol, day, market_cap, pe, eps, dividend_yield, "
                                    "high_52w, low_52w, currency, provider, collected_at AS known_at "
                           + _FUND_DAILY_WHERE + " ORDER BY symbol, day", p)
        frames["fundamentals_daily"] = await asyncio.to_thread(_frame, rows)
    if "sestante" in decl.sets:
        rows = await _rows(session, "SELECT symbol, day, tool, status, answer, answered_at AS known_at "
                           + _SESTANTE_WHERE + " ORDER BY symbol, day, tool", p)
        frames["sestante"] = await asyncio.to_thread(
            _frame, ({**r, "answer": json.dumps(r["answer"], sort_keys=True)} for r in rows))
    rows = await _rows(session, "SELECT symbol, name, asset_class, market, currency, lot_size, "
                                "sector, industry FROM instruments WHERE symbol = ANY(:u)", p)
    frames["instruments"] = await asyncio.to_thread(_frame, rows)

    data = job_dir / "data"
    data.mkdir(parents=True, exist_ok=True)
    await asyncio.to_thread(_write_frames, frames, data)
    size = sum(f.stat().st_size for f in data.iterdir() if f.is_file())
    if size > MAX_BYTES:
        raise _too_big(data, size)
    counts = {name: len(df) for name, df in frames.items()}
    del frames
    for name in (n for n in HEAVY if n in decl.sets):
        counts[name], size = await _write_heavy(session, name, decl.universe, a, b,
                                                data / name, size)
    return counts


async def _write_heavy(session: AsyncSession, name: str, universe: list[str], a: datetime,
                       b: datetime, folder: Path, size: int) -> tuple[int, int]:
    """Streams one heavy set into ``folder/<symbol>.parquet``, a chunk at a time; returns
    (rows, bytes written so far in the job). Refuses as soon as the job passes MAX_BYTES."""
    sql, lag = _HEAVY_SQL[name]
    schema = _HEAVY_SCHEMA[name]
    cols = schema.names[:-1]
    folder.mkdir(parents=True, exist_ok=True)
    rows = 0
    for sym in universe:
        path = folder / heavy_file(sym)
        writer: pq.ParquetWriter | None = None
        over = 0
        result = await session.stream(text(sql).execution_options(yield_per=CHUNK_ROWS),
                                      {"s": sym, "a": a, "b": b})
        try:
            async for part in result.partitions(CHUNK_ROWS):
                table = pa.table({**{c: [_num(r[i]) for r in part] for i, c in enumerate(cols)},
                                  "known_at": [r[1] + lag for r in part]}, schema=schema)
                if writer is None:
                    writer = pq.ParquetWriter(path, schema)
                writer.write_table(table)
                rows += len(part)
                if size + path.stat().st_size > MAX_BYTES:
                    over = size + path.stat().st_size
                    break
        finally:
            await result.close()
            if writer is not None:
                writer.close()
        if writer is not None:
            size += path.stat().st_size
        if over or size > MAX_BYTES:
            raise _too_big(folder.parent, max(over, size))
    return rows, size


__all__ = [
    "CHUNK_ROWS",
    "HEAVY",
    "MAX_BYTES",
    "MAX_LIGHT_ROWS",
    "MAX_ROWS",
    "bar_known_at",
    "build_job_data",
    "check_caps",
    "count_rows",
    "event_known_at",
    "heavy_file",
    "macro_known_at",
    "news_class_known_at",
    "prediction_known_at",
    "sentiment_known_at",
]
