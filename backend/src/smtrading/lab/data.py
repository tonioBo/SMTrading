"""The data a lab job gives the cage: Parquet files of the declared sets, cut to the period and
the universe, each row with ``known_at`` (UTC) = when SMTrading could have known it. The cage
cuts on ``known_at`` for the look-ahead check, so these rules decide what «the past» is:

- daily bars: the day itself; minute bars and ticks: their time; news: ``published_at``;
- macro: end of the period + 1 day (daily series), 7 days (weekly), 30 days (anything slower),
  because the database has no publication date;
- sentiment: the day + 1; prediction quotes: the hour + 1 hour;
- events: the expected values (forecast, previous) at ``first_seen_at`` if earlier than the
  day before the event, else the day before; the actual value at the event's time (or day)."""

import calendar
import shutil
from collections.abc import Iterable
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.lab.declaration import Declaration

MAX_ROWS = 40_000_000
MAX_BYTES = 1536 * 2**20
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


def check_caps(counts: dict[str, int]) -> None:
    total = sum(counts.values())
    if total > MAX_ROWS:
        detail = ", ".join(f"{k} {v:,}".replace(",", ".") for k, v in counts.items() if v)
        raise SMTError(ErrorCode.INVALID_ORDER,
                       f"dati troppo grandi: {total:,} righe (massimo {MAX_ROWS:,}): {detail}. "
                       "Restringi universo, periodo o insiemi.".replace(",", "."),
                       {"field": "sets", "counts": counts})


def _num(v: Any) -> Any:
    return float(v) if isinstance(v, Decimal) else v


async def _count(session: AsyncSession, sql: str, params: dict) -> int:
    return int((await session.execute(text(sql), params)).scalar() or 0)


async def count_rows(session: AsyncSession, decl: Declaration, start: date, end: date
                     ) -> dict[str, int]:
    a, b = _utc(start), _utc(end + timedelta(days=1))
    p = {"u": decl.universe, "a": a, "b": b, "da": start, "db": end}
    counts = {"bars_1d": await _count(
        session, "SELECT count(*) FROM bars_1d WHERE symbol = ANY(:u) AND day >= :da "
                 "AND day <= :db", p)}
    if "bars_1m" in decl.sets:
        counts["bars_1m"] = await _count(
            session, "SELECT count(*) FROM bars_1m WHERE symbol = ANY(:u) AND ts >= :a "
                     "AND ts < :b", p)
    if "ticks" in decl.sets:
        counts["ticks"] = await _count(
            session, "SELECT count(*) FROM price_ticks WHERE symbol = ANY(:u) AND ts >= :a "
                     "AND ts < :b", p)
    return counts


def _frame(rows: Iterable[dict]) -> pd.DataFrame:
    df = pd.DataFrame([{k: _num(v) for k, v in r.items()} for r in rows])
    return df


async def _rows(session: AsyncSession, sql: str, params: dict) -> list[dict]:
    return [dict(r._mapping) for r in (await session.execute(text(sql), params)).all()]


async def build_job_data(session: AsyncSession, decl: Declaration, start: date, end: date,
                         job_dir: Path) -> dict[str, int]:
    """Writes ``job_dir/data/<set>.parquet`` and returns the rows per set. Refuses (and
    writes nothing) over :data:`MAX_ROWS` rows or :data:`MAX_BYTES` of files."""
    check_caps(await count_rows(session, decl, start, end))
    a, b = _utc(start), _utc(end + timedelta(days=1))
    p = {"u": decl.universe, "a": a, "b": b, "da": start, "db": end}
    frames: dict[str, pd.DataFrame] = {}
    rows = await _rows(session, "SELECT DISTINCT ON (symbol, day) symbol, day, open, high, low, "
                                "close, volume FROM bars_1d WHERE symbol = ANY(:u) AND day >= :da "
                                "AND day <= :db AND provider <> 'ticks' ORDER BY symbol, day, ts",
                       p)
    frames["bars_1d"] = _frame({**r, "known_at": bar_known_at(r["day"])} for r in rows)
    if "bars_1m" in decl.sets:
        rows = await _rows(session, "SELECT symbol, ts, open, high, low, close, volume FROM bars_1m "
                                    "WHERE symbol = ANY(:u) AND ts >= :a AND ts < :b "
                                    "AND provider <> 'ticks' ORDER BY symbol, ts", p)
        frames["bars_1m"] = _frame({**r, "known_at": r["ts"] + timedelta(minutes=1)} for r in rows)
    if "ticks" in decl.sets:
        rows = await _rows(session, "SELECT symbol, ts, bid, ask, last, volume FROM price_ticks "
                                    "WHERE symbol = ANY(:u) AND ts >= :a AND ts < :b "
                                    "ORDER BY symbol, ts", p)
        frames["ticks"] = _frame({**r, "known_at": r["ts"]} for r in rows)
    if "news" in decl.sets:
        rows = await _rows(session, "SELECT published_at, title, source, provider, symbols, tone, "
                                    "language, country FROM news_items WHERE published_at >= :a "
                                    "AND published_at < :b AND symbols && CAST(:u AS varchar[]) "
                                    "ORDER BY published_at", p)
        frames["news"] = _frame({**r, "symbols": list(r["symbols"] or []),
                                 "known_at": r["published_at"]} for r in rows)
    if "macro" in decl.sets:
        rows = await _rows(session, "SELECT source, series, obs_date, period, frequency, value, "
                                    "unit FROM macro_observations WHERE upper(series) = "
                                    "ANY(CAST(:s AS varchar[])) AND obs_date <= :db "
                                    "ORDER BY series, obs_date",
                           {**p, "s": [s.upper() for s in decl.macro_series]})
        frames["macro"] = _frame({**r, "known_at": macro_known_at(
            r["obs_date"], r["period"], r["frequency"])} for r in rows)
    if "sentiment" in decl.sets:
        rows = await _rows(session, "SELECT source, series, day, value, label FROM "
                                    "sentiment_points WHERE day >= :da AND day <= :db "
                                    "ORDER BY series, day", p)
        frames["sentiment"] = _frame({**r, "known_at": sentiment_known_at(r["day"])}
                                     for r in rows)
    if "predictions" in decl.sets:
        rows = await _rows(session, "SELECT source, topic, hour, question, event, outcome, "
                                    "probability_pct, volume_24h FROM prediction_quotes "
                                    "WHERE hour >= :a AND hour < :b ORDER BY hour", p)
        frames["predictions"] = _frame({**r, "known_at": prediction_known_at(r["hour"])}
                                       for r in rows)
    if "events" in decl.sets:
        rows = await _rows(session, "SELECT id, kind, symbol, currency, title, event_time, "
                                    "event_date, importance, actual, forecast, previous, "
                                    "first_seen_at FROM calendar_events WHERE event_date >= :da "
                                    "AND event_date <= :db AND (symbol IS NULL OR symbol = ANY(:u)) "
                                    "ORDER BY event_date, id", p)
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
        frames["events"] = _frame(out)
    rows = await _rows(session, "SELECT symbol, name, asset_class, market, currency, lot_size, "
                                "sector, industry FROM instruments WHERE symbol = ANY(:u)", p)
    frames["instruments"] = _frame(rows)

    data = job_dir / "data"
    data.mkdir(parents=True, exist_ok=True)
    for name, df in frames.items():
        df.to_parquet(data / f"{name}.parquet", index=False)
    size = sum(f.stat().st_size for f in data.iterdir())
    if size > MAX_BYTES:
        shutil.rmtree(data, ignore_errors=True)
        raise SMTError(ErrorCode.INVALID_ORDER,
                       f"dati troppo grandi: {size // 2**20} MiB (massimo {MAX_BYTES // 2**20}). "
                       "Restringi universo, periodo o insiemi.", {"field": "sets"})
    return {name: len(df) for name, df in frames.items()}


__all__ = ["MAX_BYTES", "MAX_ROWS", "bar_known_at", "build_job_data", "check_caps",
           "count_rows", "event_known_at", "macro_known_at", "prediction_known_at",
           "sentiment_known_at"]
