"""«Storico» for Sestante: the price history kept in SMTrading's database, sent day by day through the standard
push contract of the nightly export (`neurograph/sender.py`). SMTrading calls Sestante, never the reverse: there is
no read access for Sestante.

    POST {SMT_NEUROGRAPH_EXPORT_URL}/storico/{tipo}/{AAAA-MM-GG}
    Authorization: Bearer <key>          Content-Type: application/x-ndjson
    X-SMT-Export-Id: smtrading:storico/{tipo}:{giorno}:{versione}-{parte}     X-SMT-Rows: <rows of the part>
    X-SMT-Parte: <n, from 1>             X-SMT-Ultima: 1 on the day's last part
    body: JSON Lines, at most PART_BYTES per part (a day too big for one file goes in parts, in time order)

Kinds (`tipo`): `1d` {simbolo, giorno, t, o, h, l, c, v, fornitore}; `1m` {simbolo, t, o, h, l, c, v, fornitore};
`prezzi` {simbolo, t, denaro, lettera, ultimo, volume, fornitore}; decimals as strings, `t` ISO UTC. A day is the
UTC day.

The kept data (`storico.dati`, since 04/12/2026), each kind off until chosen on the page:
- `notizie`: the stories first seen that day {id, titolo, sito, fornitore, pubblicata, vista, link, simboli, lingua,
  paese, tono} (never the article body); with the local model's current reading when there is one at send time
  (spec 2026-12-10, Sestante's request: what was known when) the optional {riassunto, titoli, fatto_id, n_fonti,
  giudizio {grave, direzione, importanza}, modello, versione, classified_at}. A day already confirmed is not sent
  again when the night's ripasso reads its news again: the new readings reach Sestante only with the days sent
  after them;
- `macro`: the observations written or revised that day {fonte, serie, data, periodo, valore, unita, frequenza,
  aggiornata} (the night backfill of the past arrives on its own day);
- `sentimento`: the daily points written or changed that day {fonte, serie, giorno, valore, etichetta, dati,
  aggiornato} (Fear & Greed, VIX, CFTC, GDELT's tone);
- `previsioni`: the prediction-market quotes of the day's hours {fonte, mercato, ora, tema, domanda, evento, esito,
  probabilita_pct, base_prezzo, volume_24h, unita_volume, chiusura, url};
- `eventi`: the calendar events written or changed that day {id, fonte, tipo, simbolo, valuta, titolo, ora, data,
  importanza, effettivo, previsto, precedente, modulo, link, dati, aggiornato}.
A row changed later (a revised macro value, an actual figure, a story's new symbol) comes again in a later day's
file with the same key (`id`, or fonte+serie+data, fonte+mercato+ora): the receiver keeps the latest.
A day without rows of a light kind (the kept data, `prezzi`) goes once as one empty part, so the receiver knows it is
complete; `1d`/`1m` send only the days with bars (see `plan`). 200/201 for every part = the day is `confirmed`; 400 = `rejected` (waits for a fix, one Telegram alert);
401/403, 5xx, timeout = `failed` (tried again at the next pass; an unreachable Sestante or a refused key ends the
pass). A retry sends the same export ids again: always safe. A confirmed day that the backfill or the evening refresh
changes is marked `stale` and sent again with the next version (Sestante replaces the day); a stale `1m` or `1d` day
(the backfill marks it again whenever it adds a symbol's bars: one new symbol touches almost every daily day) goes
again at most once a night: it waits while its last send is from this night's window (`night_start`). The `1d` days
never sent go before every correction, or the night would resend the same recent stretch and never reach 2015
(Sestante's post 40, 13/12/2026).

Setting `app_settings["neurograph_storico"]` = {"on", "tipi"} (default off, kinds 1d and 1m), from the «Sestante»
page. The job runs every CHECK_S in the Rome night window [NIGHT_FROM, NIGHT_TO), with the export key and the setting
on; each pass sends, per kind, at most DAYS_PER_PASS days, the most recent first, of the days that ended SETTLE ago.

Split with the «raccolta» (`neurograph/raccolta.py`, Luca): the raccolta forwards the raw provider answers the
moment they arrive (cache misses of the day, every timeframe); the storico sends what the database holds per closed
day (the consolidated bars and the collected prices, the backfill included). The backfill and the evening refresh
never go through the raccolta, so the years of history reach Sestante only here, once.
"""

import asyncio
import json
import logging
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.common.config import get_settings
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.common.logsetup import register_secret
from smtrading.common.money import decimal_to_str
from smtrading.neurograph.indirizzo import risolvi
from smtrading.neurograph.sender import (
    CONFIRMED,
    FAILED,
    REJECTED,
    TIMEOUT,
    UNAUTHORIZED,
    SendResult,
    _key,
    _message,
)
from smtrading.risk.models import AppSetting
from smtrading.storico import partitions
from smtrading.storico.models import StoricoSend
from smtrading.telegram.outbox import enqueue

log = logging.getLogger("smtrading.neurograph")

SETTINGS_KEY = "neurograph_storico"
TIPI = ("1d", "1m", "prezzi", "notizie", "macro", "sentimento", "previsioni", "eventi")
DEFAULT_TIPI = ("1d", "1m")
PRICE_TIPI = ("1d", "1m", "prezzi")
ROME = ZoneInfo("Europe/Rome")
NIGHT_FROM, NIGHT_TO = time(1, 0), time(7, 0)
CHECK_S = 300
DAYS_PER_PASS = {"1d": 60, "1m": 3, "prezzi": 2, "notizie": 30, "macro": 30, "sentimento": 30, "previsioni": 30,
                 "eventi": 30}
SETTLE = timedelta(hours=2)
ONCE_A_NIGHT = frozenset({"1m", "1d"})  # a stale day of these kinds goes again at most once a night
PART_BYTES = 48 * 1024 * 1024
FETCH = 20_000
STATE_KEY = "neurograph:storico:ultimo_invio"
PAUSE_AFTER_STOP = timedelta(hours=1)
FIRST_1D = date(2015, 1, 1)


# --- setting ------------------------------------------------------------------------------------------------------


def default() -> dict[str, Any]:
    return {"on": False, "tipi": list(DEFAULT_TIPI)}


def storico_dto(raw: Any) -> dict[str, Any]:
    out = default()
    if isinstance(raw, dict):
        if isinstance(raw.get("on"), bool):
            out["on"] = raw["on"]
        if isinstance(raw.get("tipi"), list):
            out["tipi"] = [t for t in TIPI if t in raw["tipi"]]
    return out


def clean_storico(body: dict[str, Any], current: Any) -> dict[str, Any]:
    out = storico_dto(current)
    if body.get("on") is not None:
        if not isinstance(body["on"], bool):
            raise SMTError(ErrorCode.INVALID_ORDER, "storico per il Sestante: on deve essere vero o falso",
                           {"field": "on"})
        out["on"] = body["on"]
    if body.get("tipi") is not None:
        tipi = body["tipi"]
        if not isinstance(tipi, list) or not all(isinstance(t, str) for t in tipi):
            raise SMTError(ErrorCode.INVALID_ORDER, "storico per il Sestante: tipi deve essere una lista",
                           {"field": "tipi"})
        unknown = sorted(set(tipi) - set(TIPI))
        if unknown:
            raise SMTError(ErrorCode.INVALID_ORDER,
                           f"storico per il Sestante: tipi sconosciuti {', '.join(unknown)} "
                           f"(ammessi: {', '.join(TIPI)})", {"field": "tipi"})
        out["tipi"] = [t for t in TIPI if t in tipi]
    return out


async def load_setting(session: AsyncSession) -> dict[str, Any]:
    return storico_dto(await session.scalar(select(AppSetting.value).where(AppSetting.key == SETTINGS_KEY)))


async def save_setting(session: AsyncSession, value: dict[str, Any]) -> None:
    stmt = insert(AppSetting).values(key=SETTINGS_KEY, value=value)
    await session.execute(stmt.on_conflict_do_update(index_elements=["key"], set_={"value": value}))


# --- rows ---------------------------------------------------------------------------------------------------------


def _n(v: Any) -> str | None:
    return None if v is None else decimal_to_str(v)


def _bounds(day: date) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time(0), tzinfo=UTC)
    return start, start + timedelta(days=1)


# the kept data: (table, the column that places a row in a day, SELECT …) per kind
DATI: dict[str, tuple[str, str, str]] = {
    "notizie": ("news_items", "first_seen_at",
                ("SELECT n.id, n.title, n.source, n.provider, n.published_at, n.first_seen_at, n.link, n.symbols, "
                 "n.language, n.country, n.tone, c.version AS c_version, c.model AS c_model, "
                 "c.classified_at AS c_classified_at, c.riassunto AS c_riassunto, c.titoli AS c_titoli, "
                 "c.direzione AS c_direzione, c.importanza AS c_importanza, c.grave_modello AS c_grave_modello, "
                 "c.grave_regola AS c_grave_regola, m.fatto_id, f.n_fonti "
                 "FROM news_items n "
                 "LEFT JOIN news_classifications c ON c.news_id = n.id AND c.corrente AND c.esito = 'ok' "
                 "LEFT JOIN news_fatto_membri m ON m.news_id = n.id LEFT JOIN news_fatti f ON f.id = m.fatto_id "
                 "WHERE n.first_seen_at >= :a AND n.first_seen_at < :b ORDER BY n.first_seen_at, n.id")),
    "macro": ("macro_observations", "updated_at",
              ("SELECT source, series, obs_date, period, value, unit, frequency, updated_at FROM macro_observations "
              "WHERE updated_at >= :a AND updated_at < :b ORDER BY source, series, obs_date")),
    "sentimento": ("sentiment_points", "updated_at",
                   ("SELECT source, series, day, value, label, data, updated_at FROM sentiment_points "
                   "WHERE updated_at >= :a AND updated_at < :b ORDER BY source, series, day")),
    "previsioni": ("prediction_quotes", "hour",
                   ("SELECT source, market_key, hour, topic, question, event, outcome, probability_pct, price_basis, "
                   "volume_24h, volume_unit, close_date, url FROM prediction_quotes "
                   "WHERE hour >= :a AND hour < :b ORDER BY hour, source, market_key")),
    "eventi": ("calendar_events", "updated_at",
               ("SELECT id, source, kind, symbol, currency, title, event_time, event_date, importance, actual, forecast, "
               "previous, form, link, data, updated_at FROM calendar_events "
               "WHERE updated_at >= :a AND updated_at < :b ORDER BY updated_at, id")),
}


# the light kinds: a never-sent day goes even without rows, as one empty part (`plan`)
EMPTY_TOO = frozenset({"prezzi", *DATI})


def _iso(v: Any) -> str | None:
    return None if v is None else v.isoformat()


def _reading(r: Any) -> dict[str, Any]:
    """The local model's current reading of a news row (`notizie`), when there is one."""
    if getattr(r, "c_version", None) is None:
        return {}
    from smtrading.newsllm.rules import final_grave  # the sentinel's grave, as the agents see it

    out: dict[str, Any] = {}
    if r.c_riassunto:
        out["riassunto"] = r.c_riassunto
    if r.c_titoli:
        out["titoli"] = r.c_titoli
    if getattr(r, "fatto_id", None) is not None:
        out["fatto_id"], out["n_fonti"] = r.fatto_id, r.n_fonti
    out["giudizio"] = {"grave": final_grave(r.title or "", grave_modello=bool(r.c_grave_modello),
                                            grave_regola=bool(r.c_grave_regola)),
                       "direzione": r.c_direzione, "importanza": r.c_importanza}
    out.update({"modello": r.c_model, "versione": r.c_version, "classified_at": _iso(r.c_classified_at)})
    return out


def dati_row(tipo: str, r: Any) -> dict[str, Any]:
    if tipo == "notizie":
        return {"id": r.id, "titolo": r.title, "sito": r.source, "fornitore": r.provider,
                "pubblicata": _iso(r.published_at), "vista": _iso(r.first_seen_at), "link": r.link,
                "simboli": list(r.symbols or []), "lingua": r.language, "paese": r.country, "tono": _n(r.tone),
                **_reading(r)}
    if tipo == "macro":
        return {"fonte": r.source, "serie": r.series, "data": _iso(r.obs_date), "periodo": r.period,
                "valore": _n(r.value), "unita": r.unit, "frequenza": r.frequency, "aggiornata": _iso(r.updated_at)}
    if tipo == "sentimento":
        return {"fonte": r.source, "serie": r.series, "giorno": _iso(r.day), "valore": _n(r.value),
                "etichetta": r.label, "dati": r.data, "aggiornato": _iso(r.updated_at)}
    if tipo == "previsioni":
        return {"fonte": r.source, "mercato": r.market_key, "ora": _iso(r.hour), "tema": r.topic,
                "domanda": r.question, "evento": r.event, "esito": r.outcome, "probabilita_pct": _n(r.probability_pct),
                "base_prezzo": r.price_basis, "volume_24h": r.volume_24h, "unita_volume": r.volume_unit,
                "chiusura": _iso(r.close_date), "url": r.url}
    return {"id": r.id, "fonte": r.source, "tipo": r.kind, "simbolo": r.symbol, "valuta": r.currency,
            "titolo": r.title, "ora": _iso(r.event_time), "data": _iso(r.event_date), "importanza": r.importance,
            "effettivo": r.actual, "previsto": r.forecast, "precedente": r.previous, "modulo": r.form,
            "link": r.link, "dati": r.data, "aggiornato": _iso(r.updated_at)}


def _query(tipo: str, day: date) -> tuple[str, dict[str, Any]]:
    a, b = _bounds(day)
    if tipo in DATI:
        return DATI[tipo][2], {"a": a, "b": b}
    if tipo == "1d":
        sql = ("SELECT symbol, day, ts, open, high, low, close, volume, provider FROM bars_1d WHERE day = :d "
               "ORDER BY symbol")
        return sql, {"d": day}
    if tipo == "1m":  # `s`: the symbols of the day's partition (`minute_symbols`), filled by `send_day`
        sql = ("SELECT symbol, ts, open, high, low, close, volume, provider FROM bars_1m "
               "WHERE symbol = ANY(CAST(:s AS varchar[])) AND ts >= :a AND ts < :b ORDER BY ts, symbol")
        return sql, {"a": a, "b": b, "s": []}
    sql = ("SELECT symbol, ts, bid, ask, last, volume, provider FROM price_ticks WHERE ts >= :a AND ts < :b "
           "ORDER BY ts, symbol")
    return sql, {"a": a, "b": b}


def row_of(tipo: str, r: Any) -> dict[str, Any]:
    if tipo in DATI:
        return dati_row(tipo, r)
    if tipo == "prezzi":
        return {"simbolo": r.symbol, "t": r.ts.isoformat(), "denaro": _n(r.bid), "lettera": _n(r.ask),
                "ultimo": _n(r.last), "volume": _n(r.volume), "fornitore": r.provider}
    out = {"simbolo": r.symbol}
    if tipo == "1d":
        out["giorno"] = r.day.isoformat()
    out.update({"t": r.ts.isoformat(), "o": _n(r.open), "h": _n(r.high), "l": _n(r.low), "c": _n(r.close),
                "v": _n(r.volume), "fornitore": r.provider})
    return out


# The minute day read through the primary key (symbol, ts) (revisione velocità 15/12/2026): the backfill writes the
# rows symbol by symbol, so they are not in time order (correlation of ts -0.07) and the BRIN on ts makes the old
# `ts` range read scan two thirds of the month partition (228k pages, 1.8 GB, for a day of 24/11). The symbols are
# every symbol of the day's partition (a skip scan of its primary key: one index descent per symbol), a superset of
# the day's, so the rows read are exactly the old ones; the planner, misled by the BRIN's estimate, still prefers
# it (or a sequential scan) for an array of thousands of symbols: both off in the export's transaction (measured
# on 24/11: 48k pages instead of 228k; the sort in memory, MINUTE_WORK_MEM, instead of on disk).
MINUTE_WORK_MEM = "256MB"
_SKIP_SCAN = """
WITH RECURSIVE s(symbol) AS (
    (SELECT symbol FROM {t} ORDER BY symbol LIMIT 1)
    UNION ALL
    SELECT (SELECT b.symbol FROM {t} b WHERE b.symbol > s.symbol ORDER BY b.symbol LIMIT 1) FROM s
    WHERE s.symbol IS NOT NULL)
SELECT symbol FROM s WHERE symbol IS NOT NULL
"""


async def minute_symbols(session: AsyncSession, day: date) -> list[str]:
    """Every symbol with minute bars in the partition that holds `day` (its month's, else the default one)."""
    have = await partitions.existing(session)
    name = partitions.month_name("bars_1m", day)
    table = name if name in have else "bars_1m_default"
    if table not in have:
        return []
    return list((await session.scalars(text(_SKIP_SCAN.format(t=table)))).all())


async def _minute_read(session: AsyncSession, day: date, params: dict[str, Any]) -> None:
    """Prepare the export's transaction for a minute day: the symbols in `params`, the planner on the key."""
    for setting in ("SET LOCAL enable_seqscan = off", "SET LOCAL enable_bitmapscan = off", "SET LOCAL jit = off",
                    f"SET LOCAL work_mem = '{MINUTE_WORK_MEM}'"):
        await session.execute(text(setting))
    params["s"] = await minute_symbols(session, day)


# the days with daily bars in [a, b]: one index descent per day on ix_bars_1d_day (migration 0087), instead of a
# `SELECT DISTINCT day` that read every year's partition whole at every pass (1 s, about 1.5 GB)
_DAYS_1D = """
WITH RECURSIVE d(day) AS (
    SELECT min(day) FROM bars_1d WHERE day >= :a AND day <= :b
    UNION ALL
    SELECT (SELECT min(b.day) FROM bars_1d b WHERE b.day > d.day AND b.day <= :b) FROM d WHERE d.day IS NOT NULL)
SELECT day FROM d WHERE day IS NOT NULL
"""


DAY_INDEX = "ix_bars_1d_day"
_DISTINCT_DAYS = "SELECT DISTINCT day FROM bars_1d WHERE day >= :a AND day <= :b"


async def days_with_bars_1d(session: AsyncSession, first: date, last: date) -> set[date]:
    """The days with daily bars in [first, last]; without a valid DAY_INDEX (migration not applied, an index build
    interrupted) the old full read, never thousands of them."""
    valid = await session.scalar(text(
        "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid WHERE c.relname = :n"),
        {"n": DAY_INDEX})
    sql = _DAYS_1D if valid else _DISTINCT_DAYS
    return set((await session.scalars(text(sql), {"a": first, "b": last})).all())


async def has_data(session: AsyncSession, tipo: str, day: date) -> bool:
    if tipo == "1d":
        return await session.scalar(text("SELECT 1 FROM bars_1d WHERE day = :d LIMIT 1"), {"d": day}) is not None
    a, b = _bounds(day)
    table = "bars_1m" if tipo == "1m" else "price_ticks"
    return await session.scalar(text(f"SELECT 1 FROM {table} WHERE ts >= :a AND ts < :b LIMIT 1"),
                                {"a": a, "b": b}) is not None


# --- send ---------------------------------------------------------------------------------------------------------


def export_id(tipo: str, day: date, version: int, part: int) -> str:
    return f"smtrading:storico/{tipo}:{day.isoformat()}:{version}-{part}"


async def post_part(client: httpx.AsyncClient, url: str, key: str, tipo: str, day: date, version: int, part: int,
                    last: bool, body: bytes, rows: int) -> SendResult:
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/x-ndjson",
               "X-SMT-Export-Id": export_id(tipo, day, version, part), "X-SMT-Rows": str(rows),
               "X-SMT-Parte": str(part)}
    if last:
        headers["X-SMT-Ultima"] = "1"
    target = f"{url.rstrip('/')}/storico/{tipo}/{day.isoformat()}"
    try:
        resp = await client.post(target, content=body, headers=headers, timeout=TIMEOUT)
    except httpx.HTTPError as e:
        return SendResult(FAILED, f"Il Sestante non raggiungibile ({type(e).__name__})", None, rows, stop=True)
    msg, code = _message(resp), resp.status_code
    if code in (200, 201):
        return SendResult(CONFIRMED, msg, code, rows)
    if code == 400:
        return SendResult(REJECTED, msg, code, rows)
    if code in (401, 403):
        return SendResult(UNAUTHORIZED, msg, code, rows, stop=True)
    return SendResult(FAILED, msg, code, rows, stop=code in (404, 503))


def encode_batch(tipo: str, rows: list[Any]) -> list[bytes]:
    """The JSON Lines of a batch of rows (run in a thread: a 1m day is about a million rows)."""
    return [json.dumps(row_of(tipo, r), ensure_ascii=False, separators=(",", ":")).encode("utf-8") for r in rows]


async def send_day(sessionmaker: async_sessionmaker[AsyncSession], client: httpx.AsyncClient, url: str, key: str,
                   tipo: str, day: date, version: int, *, part_bytes: int = PART_BYTES) -> SendResult:
    """Stream the day's rows from the database, send them in parts; the result of the day (the first part that is
    not confirmed, else the last one), with every row counted. The rows come FETCH at a time and are encoded, and
    the parts joined, in a thread: the event loop stays free for the other jobs."""
    sql, params = _query(tipo, day)
    total, part, result = 0, 0, None
    lines: list[bytes] = []
    size = 0

    async def flush(last: bool) -> SendResult:
        nonlocal part, lines, size
        part += 1
        body = await asyncio.to_thread(b"\n".join, lines)
        r = await post_part(client, url, key, tipo, day, version, part, last, body, len(lines))
        lines, size = [], 0
        return r

    async with sessionmaker() as session:
        if tipo == "1m":
            await _minute_read(session, day, params)
        stream = await session.stream(text(sql).execution_options(yield_per=FETCH), params)
        async for batch in stream.partitions(FETCH):
            for line in await asyncio.to_thread(encode_batch, tipo, batch):
                if lines and size + 1 + len(line) > part_bytes:
                    result = await flush(False)
                    if result.status != CONFIRMED:
                        return SendResult(result.status, result.message, result.http_status, total, result.stop)
                lines.append(line)
                size += len(line) + (1 if len(lines) > 1 else 0)
                total += 1
    result = await flush(True)  # the last part (an empty day: one empty part)
    return SendResult(result.status, result.message, result.http_status, total, result.stop)


async def _record(session: AsyncSession, tipo: str, day: date, version: int, r: SendResult) -> None:
    status = r.status if r.status in (CONFIRMED, REJECTED) else FAILED
    values = {"version": version, "status": status, "rows": r.rows, "http_status": r.http_status,
              "message": (r.message or "")[:500] or None, "sent_at": func.clock_timestamp()}
    stmt = insert(StoricoSend).values(tipo=tipo, giorno=day, attempts=1, **values)
    await session.execute(stmt.on_conflict_do_update(index_elements=["tipo", "giorno"],
                                                     set_={**values, "attempts": StoricoSend.attempts + 1}))


async def first_day(session: AsyncSession, tipo: str, now: datetime) -> date:
    """The oldest day that may hold data of `tipo` (the oldest partition of its table; the kept data: its oldest
    row; `prezzi`: the first day with ticks of its oldest partition, one indexed probe a day)."""
    if tipo in DATI:
        table, col, _ = DATI[tipo]
        oldest = await session.scalar(text(f"SELECT min({col}) FROM {table}"))
        return oldest.astimezone(UTC).date() if oldest is not None else now.astimezone(UTC).date()
    if tipo == "1d":
        return FIRST_1D
    table = "bars_1m" if tipo == "1m" else "price_ticks"
    names = sorted(n for n in await partitions.existing(session) if n.startswith(f"{table}_y"))
    if not names:
        return now.date()
    y, m = names[0].rsplit("_y", 1)[1].split("m")
    first = date(int(y), int(m), 1)
    if tipo == "prezzi":  # its empty days go too: from the first day with ticks, not the partition's first
        today = now.astimezone(UTC).date()
        while first < today and not await has_data(session, tipo, first):
            first += timedelta(days=1)
    return first


def night_start(now: datetime) -> datetime:
    """The start (NIGHT_FROM in Rome) of the night window `now` is in, or of the last one begun."""
    local = now.astimezone(ROME)
    day = local.date() if local.time() >= NIGHT_FROM else local.date() - timedelta(days=1)
    return datetime.combine(day, NIGHT_FROM, tzinfo=ROME)


async def plan(session: AsyncSession, tipo: str, now: datetime, limit: int) -> list[tuple[date, int]]:
    """(day, version) to send, most recent first: a day never sent (v1), a failed one (again), a stale one (next
    version; a 1m or 1d one only if not sent yet this night). A rejected day waits. `1d`: the stale ones come after
    all the others.

    A never-sent day of a light kind (`EMPTY_TOO`: the kept data and `prezzi`) goes even without rows, as one empty
    part, from the kind's first day on: the day is legitimately empty (no events, no quotes collected) and Sestante
    then knows it is complete, not missing. `1d` and `1m` keep «only with data»: a day without bars is a day the
    markets were closed (weekends, holidays), not a day of the series, and sending them would mean thousands of empty
    days since 2015 for nothing. The per-pass limit (DAYS_PER_PASS) caps any catch-up of empty days."""
    since = night_start(now)
    last = (now - SETTLE).astimezone(UTC).date() - timedelta(days=1)
    first = await first_day(session, tipo, now)
    sent = {r.giorno: r for r in (await session.scalars(select(StoricoSend).where(StoricoSend.tipo == tipo))).all()}
    days_1d: set[date] | None = None
    if tipo == "1d":
        days_1d = await days_with_bars_1d(session, first, last)
    out: list[tuple[date, int]] = []
    corrections: list[tuple[date, int]] = []  # 1d: after the days never sent
    day = last
    while day >= first and len(out) < limit:
        row = sent.get(day)
        if row is None:
            if tipo in EMPTY_TOO:
                has = True  # an empty day goes too, as one empty part
            elif days_1d is not None:
                has = day in days_1d
            else:
                has = await has_data(session, tipo, day)
            if has:
                out.append((day, 1))
        elif row.status == FAILED:
            out.append((day, row.version))
        elif row.status == "stale" and not (tipo in ONCE_A_NIGHT and row.sent_at is not None
                                            and row.sent_at >= since):
            (corrections if tipo == "1d" else out).append((day, row.version + 1))
        day -= timedelta(days=1)
    return (out + corrections)[:limit]


async def _alert_rejected(session: AsyncSession, tipo: str, day: date, version: int, r: SendResult) -> None:
    what = "dei prezzi" if tipo in PRICE_TIPI else "dei dati"
    text_ = (f"⚠️ Il Sestante ha rifiutato lo storico {what} di SMTrading: {tipo} del {day:%d/%m/%Y} "
             f"(versione {version}).\nMotivo: {r.message}\n"
             "Da fare: verificare il formato con il Sestante; gli altri giorni e tipi proseguono.")
    await enqueue(session, source="system:sorv", category="system", level="warning", text=text_[:3800])


async def run_storico(now: datetime, *, sessionmaker: async_sessionmaker[AsyncSession], http: httpx.AsyncClient,
                      redis: Any = None, settings: Any = None, days: dict[str, int] | None = None) -> dict | None:
    """One pass: None outside the night window, without the key or with the setting off; else the days sent."""
    settings = settings or get_settings()
    key = _key(settings)
    local = now.astimezone(ROME)
    if key is None or not NIGHT_FROM <= local.time() < NIGHT_TO:
        return None
    url = (await risolvi(sessionmaker, settings=settings)).dati
    if not url:
        return None
    async with sessionmaker() as session:
        setting = await load_setting(session)
    if not setting["on"] or not setting["tipi"]:
        return None
    register_secret(key)
    out: dict[str, list] = {"sent": []}
    for tipo in setting["tipi"]:
        async with sessionmaker() as session:
            todo = await plan(session, tipo, now, (days or DAYS_PER_PASS)[tipo])
        for day, version in todo:
            try:
                r = await send_day(sessionmaker, http, url, key, tipo, day, version)
            except Exception as e:
                log.warning("storico %s %s failed: %s", tipo, day, type(e).__name__, exc_info=True)
                r = SendResult(FAILED, f"errore interno ({type(e).__name__})", None, 0)
            async with sessionmaker() as session:
                await _record(session, tipo, day, version, r)
                if r.status == REJECTED:
                    await _alert_rejected(session, tipo, day, version, r)
                await session.commit()
            item = {"tipo": tipo, "giorno": day.isoformat(), "versione": version, "esito": r.status,
                    "http": r.http_status, "righe": r.rows, "messaggio": r.message, "at": now.isoformat()}
            out["sent"].append(item)
            log.log(logging.INFO if r.status == CONFIRMED else logging.WARNING,
                    "storico %s %s v%s: %s (%s, %s rows) %s", tipo, day, version, r.status, r.http_status, r.rows,
                    r.message)
            if redis is not None:
                try:
                    await redis.set(STATE_KEY, json.dumps(item))
                except Exception:  # noqa: BLE001
                    log.debug("storico: last send not stored")
            if r.stop:
                out["stop"] = True
                return out
    return out


class NeurographStoricoJob:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], http: httpx.AsyncClient, redis: Any, *,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC), check_s: float = CHECK_S,
                 settings: Any = None) -> None:
        self._sm, self._http, self._redis, self._clock = sessionmaker, http, redis, clock
        self._check_s, self._settings = check_s, settings
        self._paused_until: datetime | None = None

    async def tick(self) -> dict | None:
        """One pass; after a pass stopped by Sestante (unreachable, key refused, kind unknown) the next ones
        wait PAUSE_AFTER_STOP."""
        now = self._clock()
        if self._paused_until is not None and now < self._paused_until:
            return None
        try:
            out = await run_storico(now, sessionmaker=self._sm, http=self._http, redis=self._redis,
                                    settings=self._settings)
        except Exception:
            log.exception("neurograph storico failed")
            return None
        self._paused_until = now + PAUSE_AFTER_STOP if out and out.get("stop") else None
        return out

    async def run(self) -> None:
        from smtrading.worker.jobstate import job_tick
        while True:
            await self.tick()
            await job_tick()
            await asyncio.sleep(self._check_s)


async def status(session: AsyncSession, redis: Any = None) -> dict[str, Any]:
    """Per kind: days confirmed, waiting (failed or stale), rejected, the last day confirmed; and the last send."""
    rows = (await session.execute(text(
        "SELECT tipo, status, count(*) AS n, max(giorno) AS last FROM storico_sends GROUP BY tipo, status"))).all()
    per: dict[str, dict[str, Any]] = {t: {"confermati": 0, "da_rimandare": 0, "rifiutati": 0, "ultimo_giorno": None}
                                      for t in TIPI}
    for r in rows:
        p = per.get(r.tipo)
        if p is None:
            continue
        if r.status == CONFIRMED:
            p["confermati"] += r.n
            p["ultimo_giorno"] = r.last.isoformat()
        elif r.status == REJECTED:
            p["rifiutati"] += r.n
        else:
            p["da_rimandare"] += r.n
    last = None
    if redis is not None:
        try:
            raw = await redis.get(STATE_KEY)
            last = json.loads(raw) if raw else None
        except Exception:  # noqa: BLE001
            last = None
    return {"tipi": per, "ultimo_invio": last}
