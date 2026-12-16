"""Tools over the «storico dei dati» (smtrading.storico.dati): get_news_history, get_macro_history,
get_sentiment_history, get_events_history.

Read only, from SMTrading's own database: no source is called (what was not read since 04/12/2026, or by the
macro backfill, is not there). Same class as the other data reads: a valid agent (run_tool), no portfolio
permission. Tolerant arguments: dates or ISO timestamps for since/until, numbers as strings, enums in any case, a
comma list where a list is taken; an unknown series answers with the series kept, not an error. Numbers are
strings for exact precision."""

from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult
from sqlalchemy import text

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.common.money import decimal_to_str
from smtrading.mcp.dto import parse_flag, parse_int
from smtrading.mcp.runtime import ToolCtx, run_tool
from smtrading.newsllm import agenti as news_agenti

MAX_NEWS = 200
MAX_GRAVE_SCAN = 2000  # solo_gravi: the model's grave candidates read in the period, at most
MAX_POINTS = 5000
MAX_EVENTS = 500
MAX_SERIES = 10
NEWS_DAYS, MACRO_DAYS, SENTIMENT_DAYS, EVENTS_BACK, EVENTS_AHEAD = 7, 365, 90, 30, 14
EVENT_KINDS = ("macro", "earnings", "filing")
LEVELS = ("low", "medium", "high")

NOTE = ("Kept by SMTrading as it read them since 04/12/2026 (macro series also backfilled from 2000 where the "
        "source allows): an empty answer means nothing was read in the period, not that nothing happened. "
        "Context, never an order signal by itself.")


def _invalid(field: str, message: str) -> SMTError:
    return SMTError(ErrorCode.INVALID_ORDER, message, {"field": field})


def _num(v: Any) -> str | None:
    return None if v is None else decimal_to_str(v)


def _iso(v: Any) -> str | None:
    return None if v is None else v.isoformat()


def _when(v: Any, field: str, end: bool = False) -> datetime | None:
    """A date (its start; `end`: the next day's start, so the day is included) or an ISO timestamp (naive = UTC)."""
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    s = str(v).strip()
    try:
        if len(s) == 10:
            d = date.fromisoformat(s)
            return datetime.combine(d + timedelta(days=1) if end else d, time(0), tzinfo=UTC)
        ts = datetime.fromisoformat(s)
    except ValueError:
        raise _invalid(field, f"{field}: una data (AAAA-MM-GG) o un istante ISO 8601") from None
    return ts if ts.tzinfo else ts.replace(tzinfo=UTC)


def _range(since: Any, until: Any, back: int, ahead: int = 0) -> tuple[datetime, datetime]:
    now = datetime.now(UTC)
    end = _when(until, "until", end=True) or now + timedelta(days=ahead)
    start = _when(since, "since") or end - timedelta(days=back + ahead)
    if start >= end:
        raise _invalid("since", "since deve essere prima di until")
    return start, end


def _day_end(end: datetime) -> date:
    """The first day after the range (a range ending at midnight ends with the day before)."""
    return end.date() if end.time() == time(0) else end.date() + timedelta(days=1)


def _limit(v: Any, default: int, hi: int) -> int:
    n = parse_int(v, "limit", 1, hi)
    return default if n is None else n


def _list(v: Any, field: str) -> list[str]:
    """A string, a comma list or a list of strings; upper-case kept as written."""
    if v is None:
        return []
    items = v.split(",") if isinstance(v, str) else v
    if not isinstance(items, list) or not all(isinstance(x, str) for x in items):
        raise _invalid(field, f"{field}: un testo o un elenco di testi")
    return [x.strip() for x in items if x.strip()]


def _enum(v: Any, field: str, allowed: tuple[str, ...]) -> str | None:
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    s = str(v).strip().lower()
    if s not in allowed:
        raise _invalid(field, f"{field}: uno tra {', '.join(allowed)}")
    return s


# --- get_news_history ---------------------------------------------------------------------------------------------


async def _news(ctx: ToolCtx, symbol: Any, query: Any, since: Any, until: Any, limit: Any, source: Any,
                solo_gravi: Any = None) -> dict:
    start, end = _range(since, until, NEWS_DAYS)
    n = _limit(limit, 50, MAX_NEWS)
    only_grave = parse_flag(solo_gravi, "solo_gravi")
    where, params = ["n.published_at >= :a", "n.published_at < :b"], {"a": start, "b": end, "n": n * 3 + 1}
    sym = None
    if symbol is not None and str(symbol).strip():
        if not isinstance(symbol, str):
            raise _invalid("symbol", "symbol: un simbolo, es. \"AAPL\"")
        sym = symbol.strip().upper()
        # tagged by the source, or tied to it by the model: its verified symbol or a title involved (secondary too)
        # (two indexed id sets, not an OR across the join: the GIN of news_items.symbols with the day range, the
        # partial (simbolo) index and the GIN of simboli on the current readings)
        where.append("n.id IN (SELECT i.id FROM news_items i WHERE i.symbols @> ARRAY[CAST(:sym AS varchar)] "
                     "AND i.published_at >= :a AND i.published_at < :b "
                     "UNION SELECT k.news_id FROM news_classifications k WHERE k.corrente "
                     "AND (k.simbolo = :sym OR k.simboli @> ARRAY[CAST(:sym AS varchar)]))")
        params["sym"] = sym
    q = None
    if query is not None and str(query).strip():
        q = str(query).strip()
        if len(q) < 2 or len(q) > 200:
            raise _invalid("query", "query: da 2 a 200 caratteri")
        where.append("to_tsvector('simple', n.title) @@ plainto_tsquery('simple', :q)")
        params["q"] = q
    if source is not None and str(source).strip():
        where.append("(lower(n.provider) = :src OR lower(n.source) = :src)")
        params["src"] = str(source).strip().lower()
    # the current reading (the latest ok row of the news item, whatever its version)
    join = "LEFT JOIN news_classifications c ON c.news_id = n.id AND c.corrente AND c.esito = 'ok' "
    if only_grave:
        # the model's candidates; the opinion pieces are dropped below (rules.final_grave), so read them all
        where.append("(c.grave_regola OR c.grave_modello)")
        params["n"] = MAX_GRAVE_SCAN
    rows = (await ctx.session.execute(text(
        "SELECT n.id, n.title, n.source, n.provider, n.published_at, n.first_seen_at, n.link, n.symbols, "
        f"n.language, n.country, n.tone FROM news_items n {join}WHERE {' AND '.join(where)} "
        "ORDER BY n.published_at DESC, n.id DESC LIMIT :n"), params)).all()
    full = len(rows) >= params["n"]  # the rows read hit the limit: more may exist past them
    cards = await news_agenti.by_news_ids(ctx.session, [r.id for r in rows])
    if only_grave:
        rows = [r for r in rows if (cards.get(r.id) or {}).get("grave")]
    items = []
    for r in rows:
        item = {"published_at": _iso(r.published_at), "title": r.title, "site": r.source, "link": r.link,
                "symbols": list(r.symbols or []), "language": r.language, "country": r.country,
                "tone": _num(r.tone), "provider": r.provider, "first_seen_at": _iso(r.first_seen_at)}
        if r.id in cards:
            item[news_agenti.FIELD] = cards[r.id]
        items.append(item)
    items = news_agenti.uno_per_fatto(items)  # the same fact from several sources: once, the newest
    out = {"symbol": sym, "query": q, "from": start.isoformat(), "to": end.isoformat(), "count": min(len(items), n),
           "truncated": len(items) > n or full, "items": items[:n],
           "note": "Headline, site, time, link and symbols only (never the article: open the link). " + NOTE}
    if only_grave:
        out["solo_gravi"] = True
    return out


# --- get_macro_history --------------------------------------------------------------------------------------------


async def _known_series(ctx: ToolCtx, table: str) -> list[dict]:
    rows = (await ctx.session.execute(text(
        f"SELECT source, series, count(*) AS n, min({'obs_date' if table == 'macro_observations' else 'day'}) AS a, "
        f"max({'obs_date' if table == 'macro_observations' else 'day'}) AS b FROM {table} "
        "GROUP BY source, series ORDER BY source, series"))).all()
    return [{"source": r.source, "series": r.series, "points": r.n, "from": _iso(r.a), "to": _iso(r.b)} for r in rows]


async def _macro(ctx: ToolCtx, series: Any, since: Any, until: Any, limit: Any) -> dict:
    wanted = _list(series, "series")
    if not wanted:
        return {"series": [], "available": await _known_series(ctx, "macro_observations"),
                "note": "Name one or more series (e.g. \"DGS10,IT_DE_10Y\"). " + NOTE}
    if len(wanted) > MAX_SERIES:
        raise _invalid("series", f"series: al massimo {MAX_SERIES}")
    start, end = _range(since, until, MACRO_DAYS)
    n = _limit(limit, 1000, MAX_POINTS)
    out, missing = [], []
    for name in wanted:
        rows = (await ctx.session.execute(text(
            "SELECT source, series, obs_date, period, value, unit, frequency FROM macro_observations "
            "WHERE upper(series) = upper(:s) AND obs_date >= :a AND obs_date < :b ORDER BY obs_date DESC LIMIT :n"),
            {"s": name, "a": start.date(), "b": _day_end(end), "n": n + 1})).all()
        if not rows:
            missing.append(name)
            continue
        pts = [{"date": _iso(r.obs_date), "period": r.period, "value": _num(r.value)} for r in reversed(rows[:n])]
        out.append({"series": rows[0].series, "source": rows[0].source, "unit": rows[0].unit,
                    "frequency": rows[0].frequency, "points": pts, "truncated": len(rows) > n})
    answer: dict[str, Any] = {"from": start.date().isoformat(), "to": _iso(_day_end(end) - timedelta(days=1)),
                              "series": out, "note": "Points oldest first; a revised value replaces the old one. " + NOTE}
    if missing:
        answer["missing"] = missing
        answer["available"] = await _known_series(ctx, "macro_observations")
    return answer


# --- get_sentiment_history ----------------------------------------------------------------------------------------


async def _predictions(ctx: ToolCtx, topic: str, query: Any, start: datetime, end: datetime, n: int) -> dict:
    where, params = ["topic = :t", "hour >= :a", "hour < :b"], {"t": topic, "a": start, "b": end, "n": n + 1}
    if query is not None and str(query).strip():
        where.append("question ILIKE :q")
        params["q"] = f"%{str(query).strip()[:100]}%"
    rows = (await ctx.session.execute(text(
        "SELECT source, hour, question, event, outcome, probability_pct, volume_24h, volume_unit, close_date, url "
        f"FROM prediction_quotes WHERE {' AND '.join(where)} ORDER BY hour DESC, volume_24h DESC NULLS LAST "
        "LIMIT :n"), params)).all()
    quotes = [{"hour": _iso(r.hour), "source": r.source, "question": r.question, "event": r.event,
               "outcome": r.outcome, "probability_pct": _num(r.probability_pct), "volume_24h": r.volume_24h,
               "volume_unit": r.volume_unit, "close_date": _iso(r.close_date), "url": r.url} for r in rows[:n]]
    return {"topic": topic, "from": start.isoformat(), "to": end.isoformat(), "count": len(quotes),
            "truncated": len(rows) > n, "quotes": quotes,
            "note": ("Polymarket quotes as read, one per market and hour (the last of the hour), newest first: "
                     "implied probabilities, not forecasts. " + NOTE)}


async def _sentiment(ctx: ToolCtx, series: Any, topic: Any, query: Any, since: Any, until: Any,
                     limit: Any) -> dict:
    start, end = _range(since, until, SENTIMENT_DAYS)
    n = _limit(limit, 500, MAX_POINTS)
    if topic is not None and str(topic).strip():
        from smtrading.datasources.predictions import TOPICS

        return await _predictions(ctx, _enum(topic, "topic", tuple(TOPICS)) or "", query, start, end, n)
    wanted = _list(series, "series")
    if not wanted:
        return {"series": [], "available": await _known_series(ctx, "sentiment_points"),
                "topics": "fed, inflazione, lavoro, recessione, crescita, mercati (with `topic`)",
                "note": "Name a series (fear_greed, VIX, cftc:EUR, …) or a prediction `topic`. " + NOTE}
    if len(wanted) > MAX_SERIES:
        raise _invalid("series", f"series: al massimo {MAX_SERIES}")
    out, missing = [], []
    for name in wanted:
        rows = (await ctx.session.execute(text(
            "SELECT source, series, day, value, label, data FROM sentiment_points WHERE upper(series) = upper(:s) "
            "AND day >= :a AND day < :b ORDER BY day DESC LIMIT :n"),
            {"s": name, "a": start.date(), "b": _day_end(end), "n": n + 1})).all()
        if not rows:
            missing.append(name)
            continue
        pts = [{"day": _iso(r.day), "value": _num(r.value), **({"label": r.label} if r.label else {}),
                **({"data": r.data} if r.data else {})} for r in reversed(rows[:n])]
        out.append({"series": rows[0].series, "source": rows[0].source, "points": pts, "truncated": len(rows) > n})
    answer: dict[str, Any] = {"from": start.date().isoformat(), "to": end.date().isoformat(), "series": out,
                              "note": ("fear_greed: crypto 0-100 (alternative.me); VIX: Cboe close; cftc:<market>: "
                                       "speculators' net futures position (details in data); tono:<query>: GDELT's "
                                       "average tone of the coverage. Points oldest first. " + NOTE)}
    if missing:
        answer["missing"] = missing
        answer["available"] = await _known_series(ctx, "sentiment_points")
    return answer


# --- get_events_history -------------------------------------------------------------------------------------------


async def _events(ctx: ToolCtx, kind: Any, symbol: Any, currency: Any, min_importance: Any, since: Any, until: Any,
                  limit: Any) -> dict:
    start, end = _range(since, until, EVENTS_BACK, EVENTS_AHEAD)
    n = _limit(limit, 100, MAX_EVENTS)
    k = _enum(kind, "kind", EVENT_KINDS)
    where = ["event_date >= :a", "event_date < :b"]
    params: dict[str, Any] = {"a": start.date(), "b": _day_end(end), "n": n + 1}
    if k:
        where.append("kind = :k")
        params["k"] = k
    if symbol is not None and str(symbol).strip():
        where.append("symbol = :sym")
        params["sym"] = str(symbol).strip().upper()
    currencies = [c.upper() for c in _list(currency, "currency")]
    if currencies:
        where.append("upper(currency) = ANY(CAST(:cur AS varchar[]))")
        params["cur"] = currencies
    level = _enum(min_importance, "min_importance", LEVELS)
    if level and level != "low":
        where.append("importance = ANY(CAST(:lv AS varchar[]))")
        params["lv"] = list(LEVELS[LEVELS.index(level):])
    rows = (await ctx.session.execute(text(
        "SELECT source, kind, symbol, currency, title, event_time, event_date, importance, actual, forecast, previous, "
        f"form, link, data, updated_at FROM calendar_events WHERE {' AND '.join(where)} "
        "ORDER BY event_date, event_time NULLS LAST, id LIMIT :n"), params)).all()
    events = []
    for r in rows[:n]:
        e = {"date": _iso(r.event_date), "time_utc": _iso(r.event_time), "kind": r.kind, "source": r.source,
             "title": r.title}
        for f in ("symbol", "currency", "importance", "actual", "forecast", "previous", "form", "link"):
            if getattr(r, f) is not None:
                e[f] = getattr(r, f)
        if r.data:
            e["data"] = r.data
        e["updated_at"] = _iso(r.updated_at)
        events.append(e)
    return {"from": start.date().isoformat(), "to": end.date().isoformat(), "count": len(events),
            "truncated": len(rows) > n, "events": events,
            "note": ("macro: ForexFactory (forecast, previous; its file has no actual figure); earnings: the "
                     "providers' dates with the EPS estimate (actual when the provider gives it); filing: SEC EDGAR "
                     "documents. Updated when a later read changes them. " + NOTE)}


def register(mcp: MCPServer) -> None:
    @mcp.tool(structured_output=False)
    async def get_news_history(
        symbol: str | None = None, query: str | None = None, since: str | None = None, until: str | None = None,
        limit: int | str | None = 50, source: str | None = None, solo_gravi: bool | str | None = False,
    ) -> CallToolResult:
        """News SMTrading has read (its own database; no source is called): headline, site, published time, link,
        symbols, language and country when known, newest first. Filters: `symbol` (e.g. "AAPL": tagged by the
        source, or a title the local model found involved, secondary ones too), `query` (words of the headline),
        `source` (provider or site), `since` / `until` (dates or ISO timestamps; default the last 7 days), `limit`
        1-200 (default 50; `truncated` true when more exist). Never the article text: open the link. An item the
        local model has read carries `classificazione` {tipo, grave, direzione, motivo, riassunto (Italian, ≤200
        characters), titoli [{simbolo, ruolo, direzione}], simbolo_verificato, fatto_id, n_fonti, classificata_at;
        non_confermata + motivo_voce: read as an unconfirmed rumour, never decide on it} (absent: not read yet):
        the model's opinion, not a fact; verify the headline before acting. The same fact told by several sources
        is one item (the newest; `n_fonti` the sources). `solo_gravi` true: only the items it read as grave. Read
        only."""
        params = {"symbol": symbol, "query": query, "since": since, "until": until, "limit": limit, "source": source,
                  "solo_gravi": solo_gravi}
        return await run_tool("get_news_history", params,
                              lambda ctx: _news(ctx, symbol, query, since, until, limit, source, solo_gravi))

    @mcp.tool(structured_output=False)
    async def get_macro_history(
        series: list[str] | str | None = None, since: str | None = None, until: str | None = None,
        limit: int | str | None = 1000,
    ) -> CallToolResult:
        """History of the get_macro series kept by SMTrading (FRED, ECB, Eurostat; backfilled from 2000 where the
        source allows): `series` one id or up to 10 ("DGS10", "IT_DE_10Y,EA_HICP", "UNRATE_IT"), points oldest
        first (date, period, value) between `since` and `until` (dates; default the last 365 days), at most `limit`
        per series (max 5000). Without `series`, or with an unknown one: the series kept (`available`). Read only."""
        params = {"series": series, "since": since, "until": until, "limit": limit}
        return await run_tool("get_macro_history", params, lambda ctx: _macro(ctx, series, since, until, limit))

    @mcp.tool(structured_output=False)
    async def get_sentiment_history(
        series: list[str] | str | None = None, topic: str | None = None, query: str | None = None,
        since: str | None = None, until: str | None = None, limit: int | str | None = 500,
    ) -> CallToolResult:
        """Sentiment kept by SMTrading, day by day: `series` fear_greed (crypto Fear & Greed 0-100), VIX (Cboe
        close), cftc:<EUR|JPY|GBP|GOLD|WTI|SP500_EMINI|UST10Y> (speculators' net futures position), tono:<query>
        (GDELT tone); or `topic` (fed, inflazione, lavoro, recessione, crescita, mercati) for the prediction-market
        quotes read (Polymarket, one per market and hour; `query` filters the question). `since` / `until` dates
        (default the last 90 days), `limit` max 5000. Without arguments: the series kept. Read only."""
        params = {"series": series, "topic": topic, "query": query, "since": since, "until": until, "limit": limit}
        return await run_tool("get_sentiment_history", params,
                              lambda ctx: _sentiment(ctx, series, topic, query, since, until, limit))

    @mcp.tool(structured_output=False)
    async def get_events_history(
        kind: str | None = None, symbol: str | None = None, currency: str | None = None,
        min_importance: str | None = None, since: str | None = None, until: str | None = None,
        limit: int | str | None = 100,
    ) -> CallToolResult:
        """Calendar events kept by SMTrading, by date: `kind` macro (ForexFactory: time, currency, importance,
        forecast, previous), earnings (the providers' dates, EPS estimate and actual when given), filing (SEC EDGAR
        documents: form, title, link); filters `symbol`, `currency` ("USD" or "USD,EUR"), `min_importance`
        (low|medium|high), `since` / `until` (dates; default 30 days back to 14 ahead), `limit` max 500. Kept as
        read and updated when a later read changes them. Read only."""
        params = {"kind": kind, "symbol": symbol, "currency": currency, "min_importance": min_importance,
                  "since": since, "until": until, "limit": limit}
        return await run_tool("get_events_history", params, lambda ctx: _events(
            ctx, kind, symbol, currency, min_importance, since, until, limit))
