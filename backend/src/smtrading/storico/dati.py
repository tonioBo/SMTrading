"""«Storico dei dati»: what SMTrading reads from the news and the free data sources, kept in its own database as it is
read (write-through), from now on (owner decision of 04/12/2026; tables in `storico.dati_models`).

Where the rows come from (`keep_*`, called where a source really answered: a cache hit writes nothing new):
- news: the router's news answers (`marketdata.router`, per provider: Yahoo, Alpaca, Finnhub, the RSS feeds),
  GDELT's searches and the RSS fallback of `get_news_world` — headline, site, time, link, symbols, language and
  country when the source gives them. Never the article body or summary (copyright).
- macro: `get_macro`'s series (FRED, ECB, Eurostat): each read gives the latest and previous observation; the
  night backfill (`storico.dati_jobs`) the past.
- sentiment: the crypto Fear & Greed index (its last 30 days), the VIX closes, the CFTC positions (speculators' net
  per market and week) and GDELT's tone of a search (`tono:<query>`).
- predictions: the Polymarket quotes per topic, one row per market and UTC hour.
- events: ForexFactory's week, the SEC filings of a company, the earnings dates of the router's calendars.

`keep_*` never raise and never wait: they build the rows (pure) and hand them to the process's `DataWriter`
(`storico.runtime`), a no-op where the price history is not installed. The writer drops a row identical to the one
it last handed over for the same key (a cached answer read again), writes the queue every FLUSH_S in one session per
kind (news: INSERT … ON CONFLICT DO NOTHING on the link and on the headline of the day, then the new symbols merged
into the existing story; the others: upsert, `updated_at` moved only when a value changed), counts the rows written
per UTC day in Redis (`writer.DAY_KEY`) and pulses the «Fiume dei flussi» (`pulses.STORICO_D`: the origin node,
Prezzi or Fonti dati, and the kind). A failed batch is dropped and counted, never retried by the writer (the next
read brings the rows again)."""

import hashlib
import html
import logging
import re
import unicodedata
from collections import OrderedDict, deque
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import func, or_, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.flow import pulses
from smtrading.storico.dati_models import (
    CalendarEventRow,
    MacroObservation,
    NewsRow,
    PredictionQuote,
    SentimentPoint,
)
from smtrading.storico.writer import _Background, _Warn, count_rows

log = logging.getLogger("smtrading.storico")

KINDS = ("notizie", "macro", "sentimento", "previsioni", "eventi")
ORIGINS = ("px", "ds")  # the river node the rows come from: Prezzi (the router's providers) or Fonti dati
FLUSH_S = 5.0
MAX_ROWS = 50_000
SEEN_MAX = 20_000  # keys remembered per kind (a repeated identical row is not written again)
CHUNK = 500  # rows per statement (asyncpg's parameter limit)
DROP_PARAMS = re.compile(r"^(utm_|fbclid$|gclid$|guccounter$|guce_|ncid$|cmpid$|mod$|taid$|yptr$|.tsrc$)", re.IGNORECASE)


# --- normalisation ------------------------------------------------------------------------------------------------


def _hash(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def normal_link(url: str | None) -> str | None:
    """The link without what changes between two copies of one story: scheme and host case, «www.», tracking
    parameters, fragment, trailing slash. None for anything that is not http(s)."""
    if not isinstance(url, str) or not url.strip():
        return None
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        return None
    host = parts.netloc.lower().removeprefix("www.")
    query = urlencode(sorted((k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                             if not DROP_PARAMS.match(k)))
    return urlunsplit(("https", host, parts.path.rstrip("/") or "/", query, ""))


def normal_title(title: str) -> str:
    """Lower case, accents and punctuation removed, spaces collapsed: one headline in any spelling."""
    s = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode("ascii").lower()
    return " ".join(re.sub(r"[^a-z0-9]+", " ", s).split())


def _utc(ts: Any) -> datetime | None:
    if isinstance(ts, datetime):
        return ts if ts.tzinfo else ts.replace(tzinfo=UTC)
    if isinstance(ts, str) and ts.strip():
        try:
            out = datetime.fromisoformat(ts.strip())
        except ValueError:
            return None
        return out if out.tzinfo else out.replace(tzinfo=UTC)
    return None


def _dec(v: Any) -> Decimal | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        d = Decimal(str(v))
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() else None


def _cut(v: Any, n: int) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    return s[:n] or None


def period_date(period: str) -> date | None:
    """The first day of a published period: «2026-11-28», «2026-10», «2026-Q3», «2026-W45» (ISO week), «2026»."""
    p = (period or "").strip()
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", p):
            return date.fromisoformat(p)
        if m := re.fullmatch(r"(\d{4})-(\d{2})", p):
            return date(int(m[1]), int(m[2]), 1)
        if m := re.fullmatch(r"(\d{4})-?Q([1-4])", p):
            return date(int(m[1]), 3 * int(m[2]) - 2, 1)
        if m := re.fullmatch(r"(\d{4})-?W(\d{2})", p):
            return date.fromisocalendar(int(m[1]), int(m[2]), 1)
        if re.fullmatch(r"\d{4}", p):
            return date(int(p), 1, 1)
    except ValueError:
        return None
    return None


# the providers whose API gives a news text lawfully (their summary; Alpaca's content only with the connector's
# news_content): never Yahoo, RSS or GDELT (no page is ever read)
TEXT_PROVIDERS = frozenset({"alpaca", "finnhub"})
TEXT_MAX_DEFAULT = 1500
TEXT_STORE_MAX = 4000
_DROP_BLOCKS = re.compile(r"<(script|style|noscript)\b[^>]*>.*?</\1\s*>", re.IGNORECASE | re.DOTALL)
_TAG = re.compile(r"<[^>]*>")


def text_max() -> int:
    """`news_text_max_chars` from the settings (default TEXT_MAX_DEFAULT), within [200, TEXT_STORE_MAX]."""
    try:
        from smtrading.common.config import get_settings

        n = int(get_settings().news_text_max_chars)
    except Exception:  # noqa: BLE001 - no settings in this process: the default
        n = TEXT_MAX_DEFAULT
    return max(200, min(n, TEXT_STORE_MAX))


def clean_text(raw: Any, limit: int) -> str | None:
    """Plain text of a provider's news text: scripts and styles dropped, tags removed, entities decoded, spaces
    collapsed, cut at `limit` characters on a word. None when nothing is left."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    s = _TAG.sub(" ", _DROP_BLOCKS.sub(" ", raw))
    s = " ".join(html.unescape(s).split())
    if len(s) > limit:
        cut = s[:limit + 1]
        s = cut[:cut.rfind(" ")] if " " in cut else s[:limit]
    return s or None


def _item_text(provider: str, item: Any) -> tuple[str, str] | None:
    if provider not in TEXT_PROVIDERS:
        return None
    limit = text_max()
    for field, fonte in (("content", "content"), ("summary", "summary")):
        t = clean_text(getattr(item, field, None), limit)
        if t:
            return t, fonte
    return None


# --- rows (pure) --------------------------------------------------------------------------------------------------

Row = dict[str, Any]


def news_row(provider: str, title: Any, link: Any, source: Any, published_at: Any, symbols: Iterable[str] = (),
             *, language: Any = None, country: Any = None, tone: Any = None, now: datetime | None = None,
             testo: tuple[str, str] | None = None) -> Row | None:
    """One story, or None without a headline. `published_at` missing: the time it was seen. `testo`: (text, fonte)
    from a provider's API (`_item_text`), kept in `news_testi`."""
    t = " ".join(str(title or "").split())[:1000]
    if not t:
        return None
    ts = _utc(published_at) or now or datetime.now(UTC)
    norm = normal_link(link if isinstance(link, str) else None)
    title_key = _hash(f"t:{normal_title(t) or t.lower()}|{ts.astimezone(UTC).date().isoformat()}")
    syms = sorted({str(s).strip().upper()[:32] for s in symbols or () if str(s).strip()})
    return {"link_key": _hash(f"l:{norm}") if norm else title_key, "title_key": title_key, "title": t,
            "link": str(link).strip()[:2000] if norm else None, "source": _cut(source, 200),
            "provider": str(provider)[:32], "published_at": ts, "language": _cut(language, 32),
            "country": _cut(country, 64), "symbols": syms, "tone": _dec(tone),
            "_key": title_key if not norm else _hash(f"l:{norm}"), "_sig": tuple(syms),
            **({"_testo": testo} if testo else {})}


def news_rows_of_items(provider: str, items: Iterable[Any]) -> list[Row]:
    """The router's `NewsItem`s (headline, url, source, ts, symbols); the text only from TEXT_PROVIDERS' API fields
    (`_testo`: content, else summary), cleaned and cut."""
    out = []
    for n in items or ():
        r = news_row(provider, getattr(n, "headline", None), getattr(n, "url", None), getattr(n, "source", None),
                     getattr(n, "ts", None), getattr(n, "symbols", ()) or (), testo=_item_text(provider, n))
        if r is not None:
            out.append(r)
    return out


def news_rows_of_gdelt(articles: Iterable[dict], *, provider: str = "gdelt") -> list[Row]:
    out = []
    for a in articles or ():
        if not isinstance(a, dict):
            continue
        r = news_row(provider, a.get("title"), a.get("url"), a.get("domain"), a.get("seen_at"),
                     language=a.get("language"), country=a.get("country"))
        if r is not None:
            out.append(r)
    return out


def macro_rows(source: str, series: Iterable[dict]) -> list[Row]:
    """`series_item`s (value/date, previous/previous_date): up to two observations per series."""
    out = []
    for s in series or ():
        if not isinstance(s, dict) or not s.get("id"):
            continue
        for v, p in ((s.get("value"), s.get("date")), (s.get("previous"), s.get("previous_date"))):
            r = macro_row(source, s["id"], p, v, s.get("unit"), s.get("frequency"))
            if r is not None:
                out.append(r)
    return out


def macro_row(source: str, series: str, period: Any, value: Any, unit: Any = None, frequency: Any = None) -> Row | None:
    d, val = period_date(str(period or "")), _dec(value)
    if d is None or val is None:
        return None
    key = (source, str(series)[:32], d)
    return {"source": source[:16], "series": key[1], "obs_date": d, "period": str(period)[:16], "value": val,
            "unit": _cut(unit, 16), "frequency": _cut(frequency, 16), "_key": key, "_sig": str(val)}


def sentiment_row(source: str, series: str, day: Any, value: Any, label: Any = None,
                  data: dict | None = None) -> Row | None:
    d = day if isinstance(day, date) and not isinstance(day, datetime) else period_date(str(day or "")[:10])
    val = _dec(value)
    if d is None or val is None:
        return None
    key = (source[:16], str(series)[:48], d)
    return {"source": key[0], "series": key[1], "day": d, "value": val, "label": _cut(label, 64), "data": data,
            "_key": key, "_sig": (str(val), _cut(label, 64), repr(sorted((data or {}).items())))}


def feargreed_rows(index: dict) -> list[Row]:
    rows = [sentiment_row("feargreed", "fear_greed", h.get("date"), h.get("value"), h.get("classification"))
            for h in (index or {}).get("history") or [] if isinstance(h, dict)]
    return [r for r in rows if r]


def vix_rows(vix: dict) -> list[Row]:
    rows = [sentiment_row("cboe", "VIX", c.get("date"), c.get("close"))
            for c in (vix or {}).get("closes") or [] if isinstance(c, dict)]
    return [r for r in rows if r]


def cftc_rows(positions: dict) -> list[Row]:
    """Per market and report date: the speculators' net position (the whole item in `data`)."""
    out = []
    for m in (positions or {}).get("markets") or []:
        if not isinstance(m, dict) or "error" in m or not m.get("speculators"):
            continue
        r = sentiment_row("cftc", f"cftc:{m.get('id')}", m.get("report_date"), m["speculators"].get("net"),
                          data={k: m.get(k) for k in ("name", "open_interest", "open_interest_change", "speculators",
                                                       "commercials")})
        if r:
            out.append(r)
    return out


def gdelt_tone_row(query: str, tone: dict | None, now: datetime | None = None) -> Row | None:
    """GDELT's tone of the coverage of a search, as a sentiment point of the day (`tono:<query>`)."""
    if not isinstance(tone, dict):
        return None
    q = " ".join(str(query or "").split())
    series = f"tono:{q}" if len(q) <= 43 else f"tono:{_hash(q)[:16]}"
    return sentiment_row("gdelt", series, (now or datetime.now(UTC)).date(), tone.get("average"),
                         data={"query": q[:200], **{k: tone.get(k) for k in ("low", "high", "latest", "latest_at",
                                                                               "points")}})


def prediction_rows(source: str, topic: str, items: Iterable[dict], now: datetime | None = None) -> list[Row]:
    hour = (now or datetime.now(UTC)).astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    out = []
    for it in items or ():
        if not isinstance(it, dict):
            continue
        prob = _dec(it.get("probability_pct"))
        question = _cut(it.get("question"), 500)
        if prob is None or not question:
            continue
        mk = _hash(f"{it.get('url')}|{question}|{it.get('outcome') or ''}")
        close = period_date(str(it.get("close_date") or "")[:10])
        out.append({"source": source[:16], "market_key": mk, "hour": hour, "topic": str(topic)[:16],
                    "question": question, "event": _cut(it.get("event"), 500), "outcome": _cut(it.get("outcome"), 100),
                    "probability_pct": prob, "price_basis": _cut(it.get("price_basis"), 8),
                    "volume_24h": int(it["volume_24h"]) if isinstance(it.get("volume_24h"), int) else None,
                    "volume_unit": _cut(it.get("volume_unit"), 8), "close_date": close, "url": _cut(it.get("url"), 500),
                    "_key": (source, mk, hour), "_sig": (str(prob), it.get("volume_24h"))})
    return out


def _event(key: str, **f: Any) -> Row:
    sig = tuple(str(f.get(k)) for k in ("title", "event_time", "event_date", "importance", "actual", "forecast",
                                         "previous"))
    return {"event_key": _hash(key), "actual": None, "forecast": None, "previous": None, "importance": None,
            "symbol": None, "currency": None, "event_time": None, "form": None, "link": None, "data": None, **f,
            "_key": _hash(key), "_sig": sig}


def forexfactory_rows(events: Iterable[dict]) -> list[Row]:
    out = []
    for e in events or ():
        ts = _utc(e.get("time_utc")) if isinstance(e, dict) else None
        if ts is None or not e.get("title"):
            continue
        cur = _cut(e.get("currency"), 8)
        out.append(_event(f"ff|{e['title']}|{cur}|{ts.isoformat()}", source="forexfactory", kind="macro",
                          currency=cur, title=_cut(e["title"], 500), event_time=ts, event_date=ts.date(),
                          importance=_cut(e.get("importance"), 16), forecast=_cut(e.get("forecast"), 64),
                          previous=_cut(e.get("previous"), 64), actual=_cut(e.get("actual"), 64)))
    return out


def filing_rows(symbol: str, filings: Iterable[dict]) -> list[Row]:
    out = []
    for f in filings or ():
        if not isinstance(f, dict) or not f.get("link"):
            continue
        filed = period_date(str(f.get("filed") or "")[:10])
        if filed is None:
            continue
        out.append(_event(f"sec|{f['link']}", source="sec_edgar", kind="filing", symbol=_cut(symbol, 32),
                          title=_cut(f.get("title") or f.get("form"), 500) or "filing",
                          event_time=_utc(f.get("accepted")), event_date=filed, form=_cut(f.get("form"), 16),
                          link=_cut(f["link"], 500),
                          data={"items": f.get("items") or [], "report_date": f.get("report_date")}))
    return out


def earnings_rows(provider: str, events: Iterable[Any]) -> list[Row]:
    """The router's `CalendarEvent`s of kind earnings: estimate as forecast, the reported EPS as actual."""
    out = []
    for ev in events or ():
        if getattr(ev, "kind", None) != "earnings" or not isinstance(getattr(ev, "date", None), date):
            continue
        data = {k: str(v) for k, v in (getattr(ev, "data", None) or {}).items()}
        out.append(_event(f"earn|{ev.symbol}|{ev.date.isoformat()}", source=str(provider)[:32], kind="earnings",
                          symbol=_cut(ev.symbol, 32), title="Risultati trimestrali", event_date=ev.date,
                          forecast=_cut(data.get("eps_estimate"), 64), actual=_cut(data.get("eps_actual"), 64),
                          data=data or None))
    return out


# --- write-through (never raises) ---------------------------------------------------------------------------------


def _offer(kind: str, origin: str, build: Callable[[], list[Row]]) -> None:
    from smtrading.storico import runtime

    rt = runtime.current()
    if rt is None:
        return
    try:
        rows = build()
    except Exception:
        log.debug("storico dati: %s rows not built", kind, exc_info=True)
        return
    if rows:
        rt.dati.offer(kind, rows, origin)


def keep_news(provider: str, items: Iterable[Any], origin: str = "px") -> None:
    _offer("notizie", origin, lambda: news_rows_of_items(provider, items))


def keep_gdelt(query: str, result: dict) -> None:
    _offer("notizie", "ds", lambda: news_rows_of_gdelt((result or {}).get("articles") or []))
    _offer("sentimento", "ds", lambda: [r for r in [gdelt_tone_row(query, (result or {}).get("tone"))] if r])


def keep_macro(source: str, series: Iterable[dict]) -> None:
    _offer("macro", "ds", lambda: macro_rows(source, series))


def keep_macro_rows(rows: list[Row]) -> None:
    _offer("macro", "ds", lambda: rows)


def keep_sentiment(rows_of: Callable[[], list[Row]]) -> None:
    _offer("sentimento", "ds", rows_of)


def keep_predictions(source: str, topic: str, items: Iterable[dict]) -> None:
    _offer("previsioni", "ds", lambda: prediction_rows(source, topic, items))


def keep_events(rows_of: Callable[[], list[Row]], origin: str = "ds") -> None:
    _offer("eventi", origin, rows_of)


# --- store --------------------------------------------------------------------------------------------------------


def _clean(rows: list[Row]) -> list[Row]:
    return [{k: v for k, v in r.items() if not k.startswith("_")} for r in rows]


def _last_per_key(rows: list[Row], key: Callable[[Row], Any]) -> list[Row]:
    out: dict[Any, Row] = {}
    for r in rows:
        out[key(r)] = r
    return list(out.values())


def _chunks(rows: list[Row]) -> list[list[Row]]:
    return [rows[i:i + CHUNK] for i in range(0, len(rows), CHUNK)]


_MERGE_SYMBOLS = """
UPDATE news_items n
SET symbols = ARRAY(SELECT DISTINCT s FROM unnest(n.symbols || string_to_array(v.syms, ',')::varchar[]) s ORDER BY s),
    language = COALESCE(n.language, v.lang), country = COALESCE(n.country, v.country)
FROM unnest(CAST(:lk AS varchar[]), CAST(:tk AS varchar[]), CAST(:syms AS varchar[]), CAST(:lang AS varchar[]),
            CAST(:country AS varchar[])) AS v(lk, tk, syms, lang, country)
WHERE (n.link_key = v.lk OR n.title_key = v.tk)
  AND (NOT n.symbols @> string_to_array(v.syms, ',')::varchar[]
       OR (n.language IS NULL AND v.lang IS NOT NULL) OR (n.country IS NULL AND v.country IS NOT NULL))
"""


_KEEP_TEXT = """
INSERT INTO news_testi (news_id, testo, fonte, provider)
SELECT n.id, v.testo, v.fonte, v.provider
FROM unnest(CAST(:lk AS varchar[]), CAST(:tk AS varchar[]), CAST(:testo AS varchar[]), CAST(:fonte AS varchar[]),
            CAST(:provider AS varchar[]), CAST(:source AS varchar[])) AS v(lk, tk, testo, fonte, provider, source)
JOIN news_items n ON (n.link_key = v.lk AND v.lk <> v.tk)
                  OR (n.title_key = v.tk AND lower(n.source) IS NOT DISTINCT FROM lower(v.source))
ON CONFLICT (news_id) DO NOTHING
"""


async def write_news(session: AsyncSession, rows: list[Row]) -> int:
    """New stories inserted (a link or a headline of the day already kept: not again); the symbols, language and
    country a known story did not have yet are added to it; the provider's text (`_testo`) of a story kept without
    one (the first text stays), by link, or by headline only from the same source: a copy of a true headline must not
    put its own text under it. Returns the stories inserted."""
    rows = _last_per_key(rows, lambda r: r["link_key"])
    inserted: set[str] = set()
    for chunk in _chunks(_clean(rows)):
        stmt = insert(NewsRow).values(chunk).on_conflict_do_nothing().returning(NewsRow.link_key)
        inserted |= set((await session.execute(stmt)).scalars().all())
    rest = [r for r in rows if r["link_key"] not in inserted and (r["symbols"] or r["language"] or r["country"])]
    for chunk in _chunks(rest):
        await session.execute(text(_MERGE_SYMBOLS), {
            "lk": [r["link_key"] for r in chunk], "tk": [r["title_key"] for r in chunk],
            "syms": [",".join(r["symbols"]) for r in chunk], "lang": [r["language"] for r in chunk],
            "country": [r["country"] for r in chunk]})
    with_text = [r for r in rows if r.get("_testo")]
    for chunk in _chunks(with_text):
        await session.execute(text(_KEEP_TEXT), {
            "lk": [r["link_key"] for r in chunk], "tk": [r["title_key"] for r in chunk],
            "testo": [r["_testo"][0][:TEXT_STORE_MAX] for r in chunk], "fonte": [r["_testo"][1] for r in chunk],
            "provider": [r["provider"] for r in chunk], "source": [r["source"] for r in chunk]})
    return len(inserted)


async def _upsert(session: AsyncSession, model: Any, rows: list[Row], keys: tuple[str, ...],
                  update: tuple[str, ...], *, keep_old: tuple[str, ...] = ()) -> int:
    """Insert or update (only when a column of `update` changed: then `updated_at` moves); a column of `keep_old`
    keeps its stored value when the new one is null. Returns the rows inserted or changed."""
    rows = _last_per_key(_clean(rows), lambda r: tuple(r[k] for k in keys))
    table = model.__table__
    n = 0
    for chunk in _chunks(rows):
        stmt = insert(model).values(chunk)
        ex = stmt.excluded
        sets: dict[str, Any] = {c: (func.coalesce(getattr(ex, c), getattr(table.c, c)) if c in keep_old
                                    else getattr(ex, c)) for c in update}
        if "updated_at" in table.c:
            sets["updated_at"] = func.now()
        changed = or_(*(getattr(table.c, c).is_distinct_from(sets[c]) for c in update))
        stmt = stmt.on_conflict_do_update(index_elements=list(keys), set_=sets, where=changed)
        result = await session.execute(stmt)
        n += int(getattr(result, "rowcount", 0) or 0)
    return n


async def write_macro(session: AsyncSession, rows: list[Row]) -> int:
    return await _upsert(session, MacroObservation, rows, ("source", "series", "obs_date"),
                         ("value", "period", "unit", "frequency"))


async def write_sentiment(session: AsyncSession, rows: list[Row]) -> int:
    return await _upsert(session, SentimentPoint, rows, ("source", "series", "day"), ("value", "label", "data"))


async def write_predictions(session: AsyncSession, rows: list[Row]) -> int:
    return await _upsert(session, PredictionQuote, rows, ("source", "market_key", "hour"),
                         ("probability_pct", "price_basis", "volume_24h", "question", "event", "close_date"))


async def write_events(session: AsyncSession, rows: list[Row]) -> int:
    """Upsert by `event_key`: forecast, previous and actual keep their stored value when a later read lacks it."""
    return await _upsert(session, CalendarEventRow, rows, ("event_key",),
                         ("title", "event_time", "event_date", "importance", "actual", "forecast", "previous", "form",
                          "link", "data"), keep_old=("actual", "forecast", "previous", "event_time", "data"))


WRITERS: dict[str, Callable[[AsyncSession, list[Row]], Any]] = {
    "notizie": write_news, "macro": write_macro, "sentimento": write_sentiment, "previsioni": write_predictions,
    "eventi": write_events,
}


# --- writer -------------------------------------------------------------------------------------------------------


class DataWriter(_Background):
    """The queue of the data rows of one process (see the module doc)."""

    def __init__(self, sessionmaker: Callable[[], Any], *, redis: Any = None, max_rows: int = MAX_ROWS,
                 flush_s: float = FLUSH_S) -> None:
        super().__init__(flush_s)
        self._sm, self._redis, self._max = sessionmaker, redis, max_rows
        self._q: deque[tuple[str, str, Row]] = deque()
        self._seen: dict[str, OrderedDict] = {k: OrderedDict() for k in KINDS}
        self.kept = self.deduped = self.dropped = self.written = self.errors = 0
        self.per_kind: dict[str, int] = dict.fromkeys(KINDS, 0)
        self._dropped_seen = 0
        self._warn = _Warn()

    def pending(self) -> bool:
        return bool(self._q)

    def offer(self, kind: str, rows: list[Row], origin: str = "ds") -> None:
        try:
            if kind not in KINDS:
                return
            seen = self._seen[kind]
            for r in rows:
                key, sig = r["_key"], r.get("_sig")
                if key in seen and seen[key] == sig:
                    self.deduped += 1
                    continue
                seen[key] = sig
                seen.move_to_end(key)
                if len(seen) > SEEN_MAX:
                    seen.popitem(last=False)
                if len(self._q) >= self._max:
                    self._q.popleft()
                    self.dropped += 1
                    self._warn("storico dati: queue full (%s): oldest dropped, %s so far", self._max, self.dropped)
                self._q.append((kind, origin if origin in ORIGINS else "ds", r))
                self.kept += 1
            self._kick()
        except Exception:  # noqa: BLE001  never in the way of a read
            self.errors += 1
            self._warn("storico dati: %s rows not kept", kind)

    async def _flush(self) -> int:
        items = list(self._q)
        self._q.clear()
        if not items:
            return 0
        groups: dict[tuple[str, str], list[Row]] = {}
        for kind, origin, row in items:
            groups.setdefault((kind, origin), []).append(row)
        total = 0
        dropped, self._dropped_seen = self.dropped - self._dropped_seen, self.dropped
        for (kind, origin), rows in groups.items():
            try:
                async with self._sm() as session:
                    n = await WRITERS[kind](session, [dict(r) for r in rows])
                    await session.commit()
            except Exception as e:  # noqa: BLE001  dropped, counted; the next read brings them again
                self.errors += 1
                seen = self._seen[kind]
                for r in rows:
                    seen.pop(r["_key"], None)
                self._warn("storico dati: %s %s rows not written (%s)", len(rows), kind, type(e).__name__)
                await pulses.add(self._redis, pulses.STORICO_D, origin, kind, ok=False)
                continue
            self.written += n
            self.per_kind[kind] += n
            total += n
            await count_rows(self._redis, kind, n)
            if n > 0 or dropped:
                await pulses.add(self._redis, pulses.STORICO_D, origin, kind, ok=not dropped, n=max(n, 1))
        return total

    def stats(self) -> dict[str, Any]:
        return {"in_coda": len(self._q), "tenuti": self.kept, "uguali": self.deduped, "scartati": self.dropped,
                "scritti": self.written, "errori": self.errors, "per_tipo": dict(self.per_kind)}
