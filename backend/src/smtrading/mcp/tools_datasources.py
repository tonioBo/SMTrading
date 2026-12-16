"""Read-only tools over the free data sources (`smtrading.datasources`, spec 2026-12-01):
get_economic_calendar (ForexFactory), get_company_filings (SEC EDGAR), get_macro (FRED for
the US, the ECB and Eurostat for the euro area), get_sentiment (alternative.me's crypto
Fear & Greed, FINRA short volume, CFTC positions, the Cboe VIX), get_news_world (GDELT),
get_predictions (the prediction markets Kalshi and Polymarket).

No portfolio permission needed and nothing is written but the connectors' health. Every
source is a connector (off → PROVIDER_UNAVAILABLE «fonte disattivata»); a source that does
not answer → PROVIDER_UNAVAILABLE with a plain Italian message. Answers carry the citations
the sources' terms require.

Time cap: a tool never waits a source longer than `SECTION_CAP_S` (Paperclip's gateway drops
a slow call and with it the agent's whole connection). The connector rows are read first
in the call's session; then every source of the answer reads in a task of its own (its own
HTTP client, health written in its own session), all together. A source still reading at
the cap leaves its section as «lento: riprova tra poco» (a tool of one source: the error
PROVIDER_UNAVAILABLE, `details.reason` slow) and goes on in the background to fill the
cache, so the next call finds it; a call that finds the same read still running waits for
it instead of starting another (`_background`).
"""

import asyncio
import functools
import logging
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.datasources import (
    cboe,
    cftc,
    ecb,
    eurostat,
    feargreed,
    finra,
    fred,
    gateway,
    gdelt,
    kalshi,
    polymarket,
    sec_edgar,
)
from smtrading.datasources import forexfactory as ff
from smtrading.datasources.base import DATA_SOURCES, cache_json
from smtrading.datasources.gateway import prepare_source, unavailable, use_source
from smtrading.datasources.predictions import TOPICS as PREDICTION_TOPICS
from smtrading.informazioni import macro
from smtrading.informazioni import servizio as informazioni_servizio
from smtrading.marketdata.types import Capability
from smtrading.mcp.runtime import ToolCtx, get_runtime, run_tool
from smtrading.mcp.tools_market import _date, _int, _invalid, _str
from smtrading.newsllm import agenti as news_agenti
from smtrading.storico import dati as storico_dati

MAX_FILINGS = 50
MAX_FORMS = 10
REGIONS = ("us", "euro")
# region -> its sections: (connector, module, display name)
MACRO_SECTIONS = {"us": (("fred", fred, "FRED"),),
                  "euro": (("ecb", ecb, "BCE"), ("eurostat", eurostat, "Eurostat"))}
SENTIMENT_PARTS = ("fear_greed", "short_volume", "positioning", "vix")
MAX_DAYS = 30
MAX_ARTICLES = 50
_LANGUAGE = re.compile(r"^[a-z]{3,15}$")
_CURRENCY = re.compile(r"^[A-Z]{3}$")
_FORM = re.compile(r"^[A-Z0-9 -]{1,12}(/A)?$")

CALENDAR_NOTE = ("Times in UTC and Rome time. `forecast` and `previous` as published by "
                 "ForexFactory; the actual figure is not in this calendar. `esito` (high-importance "
                 "USD/EUR releases, when SMTrading's local "
                 "model found it): `uscito` the value written in the news after the release "
                 "(`come_scritto`, checked in their text), `rispetto_attese` sopra|sotto|in_linea "
                 "against `forecast` (computed, not the model's), `pressione_tassi` and `lettura` "
                 "the model's reading; with `fonte` FRED (US data) all computed by code from the "
                 "official series (may differ by 0.1 from the release by rounding); «dato non "
                 "trovato nelle notizie» when no news carried it. "
                 "The file is read at most once an hour; `stale: true` means the last read failed "
                 "and this is the previous copy.")
FILINGS_NOTE = ("`facts`: latest values from the structured data of the 10-K/10-Q filings "
                "(`quarter`: the latest 3-month period, `year`: the latest fiscal year), null for "
                "companies without US-GAAP data. Official documents: read them, they are not "
                "signals by themselves.")


log = logging.getLogger(__name__)

SECTION_CAP_S = 8.0  # the longest wait for the sources of one answer
NEWS_CAP_S = 6.5  # GDELT (two requests 6 s apart), then the RSS fallback
RSS_CAP_S = 2.0
SLOW_STATUS = "lento: riprova tra poco"
# key of a read -> its task, while it runs (a slow read finishes in the background)
_background: dict[str, asyncio.Task] = {}


def _now() -> datetime:
    return datetime.now(UTC)


def _sessionmaker():
    return get_runtime().sessionmaker


def _slow(name: str) -> SMTError:
    return unavailable(name, f"{DATA_SOURCES[name].label}: risposta lenta, la lettura continua "
                             "in sottofondo: riprova tra poco", "slow")


def _forget(key: str, task: asyncio.Task) -> None:
    if _background.get(key) is task:
        del _background[key]
    if not task.cancelled() and task.exception() is not None:  # retrieved: no warning
        log.debug("data source read %s ended with %r", key, task.exception())


async def _start(ctx: ToolCtx, name: str, key: str,
                 fn: Callable[[Any], Awaitable[Any]]) -> asyncio.Task:
    """The connector read in the call's session (off: PROVIDER_UNAVAILABLE now), then
    `fn(source)` as a task that never touches that session; the same read still running
    (`key`) is joined, not repeated."""
    prep = await prepare_source(ctx.session, name)
    loop = asyncio.get_running_loop()
    running = _background.get(key)
    if running is not None and not running.done() and running.get_loop() is loop:
        return running
    sessionmaker, redis = _sessionmaker(), ctx.redis

    async def read() -> Any:
        async with use_source(prep, sessionmaker, redis) as src:
            return await fn(src)

    task = loop.create_task(read(), name=f"smt-ds:{key}")
    _background[key] = task
    task.add_done_callback(functools.partial(_forget, key))
    return task


async def _finish(started: asyncio.Task | BaseException, name: str, deadline: float) -> Any:
    """The read's result by `deadline` (loop time), else the «slow» error (the read goes on)."""
    if isinstance(started, BaseException):
        raise started
    left = deadline - asyncio.get_running_loop().time()
    done, _ = await asyncio.wait({started}, timeout=max(0.0, left))
    if not done:
        raise _slow(name)
    return started.result()


async def _capped(ctx: ToolCtx, name: str, key: str, fn: Callable[[Any], Awaitable[Any]],
                  cap: float = SECTION_CAP_S) -> Any:
    """`fn(source)` within `cap` seconds (a tool of one source)."""
    task = await _start(ctx, name, key, fn)
    return await _finish(task, name, asyncio.get_running_loop().time() + cap)


# a section to read: (the answer's fields, connector, key of the read, fn(source))
Spec = tuple[dict, str, str, Callable[[Any], Awaitable[Any]]]


async def _run_sections(ctx: ToolCtx, specs: list[Spec], wrap=None) -> list[dict]:
    """Every section guarded (`_guarded`), the sources reading together within one
    `SECTION_CAP_S`; the connector rows read one after the other in the call's session.
    `wrap(data)` turns a read's result into the section's fields (default: as is)."""
    started: list[asyncio.Task | BaseException] = []
    for _, name, key, fn in specs:
        try:
            started.append(await _start(ctx, name, key, fn))
        except SMTError as e:
            started.append(e)
    deadline = asyncio.get_running_loop().time() + SECTION_CAP_S
    out = []
    for (base, name, _, _), t in zip(specs, started, strict=True):
        async def read(t=t, name=name) -> dict:
            data = await _finish(t, name, deadline)
            return wrap(data) if wrap else data
        out.append(await _guarded(base, read))
    return out


def _currencies(v: Any) -> set[str] | None:
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    if not isinstance(v, str):
        raise _invalid("currency", "currency must be a string like \"USD\" or \"USD,EUR\"")
    out = {c.strip().upper() for c in v.split(",") if c.strip()}
    if not out or any(not (_CURRENCY.match(c) or c == "ALL") for c in out):
        raise _invalid("currency", "currency: codici di tre lettere, es. \"USD\" o \"USD,EUR\"")
    return out


def _importance(v: Any) -> str:
    if v is None:
        return "low"
    if not isinstance(v, str) or v.strip().lower() not in ff.LEVELS:
        raise _invalid("min_importance", "min_importance: low, medium o high")
    return v.strip().lower()


def _week_range(start: date | None, end: date | None, now: datetime) -> tuple[date, date]:
    sunday, saturday = ff.current_week(now)
    last = saturday + timedelta(days=1)  # late Saturday in New York is Sunday in Rome
    start, end = start or sunday, end or last
    for field, d in (("from_date", start), ("to_date", end)):
        if not sunday <= d <= last:
            raise _invalid(field, f"{field}: solo la settimana in corso, dal "
                                  f"{sunday.strftime('%d/%m')} al {last.strftime('%d/%m')}")
    if start > end:
        raise _invalid("from_date", "from_date dopo to_date")
    return start, end


async def _economic_calendar(ctx: ToolCtx, currency: Any, min_importance: Any,
                             from_date: Any, to_date: Any) -> dict:
    currencies = _currencies(currency)
    level = _importance(min_importance)
    now = _now()
    start, end = _week_range(_date(from_date, "from_date"), _date(to_date, "to_date"), now)
    week = await _capped(ctx, "forexfactory", "forexfactory:week",
                         lambda src: src.week(now=now))
    events = ff.filter_events(week["events"], currencies=currencies, min_importance=level,
                              start=start, end=end)
    esiti = await informazioni_servizio.esiti_macro(ctx.session, [macro.chiave(e) for e in events])
    events = [{**e, "esito": esiti[macro.chiave(e)]} if macro.chiave(e) in esiti else e for e in events]
    sunday, saturday = ff.current_week(now)
    return {"source": "ForexFactory", "week": {"from": sunday.isoformat(),
                                               "to": saturday.isoformat()},
            "fetched_at": week["fetched_at"], "stale": week["stale"], "count": len(events),
            "events": events, "note": CALENDAR_NOTE}


def _forms(v: Any) -> tuple[str, ...]:
    if v is None:
        return sec_edgar.DEFAULT_FORMS
    if not isinstance(v, list) or not v or len(v) > MAX_FORMS:
        raise _invalid("forms", f"forms: un elenco da 1 a {MAX_FORMS} tipi, es. [\"8-K\", \"10-Q\"]")
    out = []
    for f in v:
        if not isinstance(f, str) or not _FORM.match(f.strip().upper()):
            raise _invalid("forms", "forms: tipi di documento come \"8-K\", \"10-Q\", \"10-K\", \"4\"")
        out.append(f.strip().upper().removesuffix("/A"))
    return tuple(dict.fromkeys(out))


async def _company_filings(ctx: ToolCtx, symbol: Any, forms: Any, limit: Any) -> dict:
    sym = _str(symbol, "symbol").upper()
    wanted = _forms(forms)
    n = _int(limit, "limit", 20, MAX_FILINGS)
    try:
        out = await _capped(ctx, "sec_edgar", f"sec_edgar:{sym}:{','.join(wanted)}:{n}",
                            lambda src: src.company(sym, wanted, n))
    except LookupError:
        raise SMTError(ErrorCode.SYMBOL_NOT_FOUND,
                       "SEC EDGAR non conosce questo simbolo: solo società quotate negli USA",
                       {"symbol": sym}) from None
    return {"source": "SEC EDGAR", **out,
            "company_page": ("https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany"
                             f"&CIK={out['cik']:010d}"),
            "note": FILINGS_NOTE}


def _region(v: Any) -> tuple[str, ...]:
    if v is None or (isinstance(v, str) and not v.strip()):
        return REGIONS
    if not isinstance(v, str) or v.strip().lower() not in REGIONS:
        raise _invalid("region", "region: us o euro (vuoto: entrambe)")
    return (v.strip().lower(),)


_STATUS = {"not_configured": "non configurato", "disabled": "disattivata",
           "slow": SLOW_STATUS}


async def _guarded(base: dict, read) -> dict:
    """`base` plus what `read()` gives, `status` ok; a source that is off, not configured or
    down becomes the section's `status` and `message` (its error kept in `_error`)."""
    try:
        data = await read()
    except SMTError as e:
        if e.code != ErrorCode.PROVIDER_UNAVAILABLE:
            raise
        reason = (e.details or {}).get("reason")
        return {**base, "status": _STATUS.get(reason, "non disponibile"), "message": e.message,
                "_error": e}
    return {**base, "status": "ok", **data}


def _macro_spec(region: str, name: str, mod: Any, source: str) -> Spec:
    base = {"region": region, "source": source, "attribution": mod.ATTRIBUTION}
    if name == "fred":
        base["excluded"] = fred.EXCLUDED_NOTE
    return base, name, f"{name}:snapshot", lambda src: src.snapshot()


def _sections_or_raise(sections: list[dict]) -> list[dict]:
    errors = [s.pop("_error") for s in sections if "_error" in s]
    if errors and len(errors) == len(sections):
        raise errors[0]
    return sections


async def _macro(ctx: ToolCtx, region: Any) -> dict:
    regions = _region(region)
    sections = await _run_sections(
        ctx, [_macro_spec(r, *part) for r in regions for part in MACRO_SECTIONS[r]],
        wrap=lambda series: {"series": series})
    for s in sections:
        s.setdefault("series", [])
    return {"as_of": _now(), "sections": _sections_or_raise(sections),
            "note": ("Fixed list of series: latest value, its date, the previous value and the "
                     "change. Context for risk and sizing, never an order signal by itself.")}


# ---- get_sentiment -----------------------------------------------------------------------

SENTIMENT_NOTE = (
    "Sections: fear_greed (crypto, 0 = extreme fear, 100 = extreme greed), short_volume "
    "(FINRA: the day's volume of sales marked short, market makers included, not the short "
    "interest; short_ratio = short / total), positioning (CFTC, positions of Tuesday published "
    "on Friday: speculators = non-commercial traders, commercials = hedgers), vix (Cboe daily "
    "closes and where the latest sits in the last year). Context for risk, never an order "
    "signal by itself; cite the attribution of a section you use.")


def _parts(v: Any, symbol: str | None) -> tuple[str, ...]:
    if v is None or (isinstance(v, str) and not v.strip()):
        return tuple(p for p in SENTIMENT_PARTS if p != "short_volume" or symbol)
    items = v.split(",") if isinstance(v, str) else v
    if not isinstance(items, list) or not items:
        raise _invalid("parts", "parts: un elenco tra " + ", ".join(SENTIMENT_PARTS))
    out = []
    for p in items:
        p = p.strip().lower() if isinstance(p, str) else p
        if p not in SENTIMENT_PARTS:
            raise _invalid("parts", "parts: un elenco tra " + ", ".join(SENTIMENT_PARTS))
        out.append(p)
    if "short_volume" in out and not symbol:
        raise _invalid("symbol", "short_volume richiede symbol (un titolo USA, es. \"AAPL\")")
    return tuple(p for p in SENTIMENT_PARTS if p in out)


def _sentiment_spec(part: str, symbol: str | None, days: int, explicit: bool) -> Spec | dict:
    """The section's read, or the section itself when nothing is to be read."""
    if part == "fear_greed":
        base = {"part": part, "source": "alternative.me", "attribution": feargreed.ATTRIBUTION}
        return base, "feargreed", f"feargreed:{days}", lambda s: s.index(days)
    if part == "positioning":
        base = {"part": part, "source": "CFTC", "attribution": cftc.ATTRIBUTION}
        return base, "cftc", "cftc:positions", lambda s: s.positions()
    if part == "vix":
        base = {"part": part, "source": "Cboe", "attribution": cboe.ATTRIBUTION}
        return base, "cboe", f"cboe:{days}", lambda s: s.vix(days)
    base = {"part": part, "source": "FINRA", "attribution": finra.TERMS}
    not_us = SMTError(ErrorCode.SYMBOL_NOT_FOUND,
                      "FINRA: volume allo scoperto solo per i titoli quotati negli USA",
                      {"symbol": symbol})
    if finra.finra_symbol(symbol or "") is None:
        if explicit:
            raise not_us
        return {**base, "status": "non applicabile", "message": not_us.message}
    n, now = min(days, finra.MAX_DAYS), _now()

    async def read(src) -> dict:
        try:
            return await src.short_volume(symbol, n, now=now)
        except LookupError:
            return {"symbol": finra.finra_symbol(symbol), "days": [], "_none": True}

    return base, "finra", f"finra:{symbol}:{n}:{now:%Y%m%d}", read


async def _sentiment(ctx: ToolCtx, symbol: Any, parts: Any, days: Any) -> dict:
    sym = _str(symbol, "symbol").upper() if symbol is not None and str(symbol).strip() else None
    wanted = _parts(parts, sym)
    n = _int(days, "days", 5, MAX_DAYS)
    explicit = parts is not None and wanted == ("short_volume",)
    plan = [_sentiment_spec(p, sym, n, explicit) for p in wanted]
    read = await _run_sections(ctx, [x for x in plan if isinstance(x, tuple)])
    sections = [x if isinstance(x, dict) else read.pop(0) for x in plan]
    for out in sections:
        if out.pop("_none", False):
            if explicit:
                raise SMTError(ErrorCode.SYMBOL_NOT_FOUND, "FINRA non ha dati per questo "
                               "simbolo negli ultimi giorni pubblicati", {"symbol": sym})
            out.update(status="nessun dato", message="FINRA non ha dati per questo simbolo "
                                                     "negli ultimi giorni pubblicati")
    return {"as_of": _now(), "sections": _sections_or_raise(sections), "note": SENTIMENT_NOTE}


# ---- get_news_world ----------------------------------------------------------------------

NEWS_WORLD_NOTE = (
    "Articles GDELT saw in the period, newest first (title, link, site, language, country, "
    "seen_at UTC): read them before using one. `tone`: the average tone of all the matching "
    "coverage (below 0 = negative, typically between -10 and +10), with its lowest, highest "
    "and latest point; null when nothing matched or GDELT refused the second request "
    "(`tone_error`). A world-news context, never an order signal by itself. One search every "
    "5 seconds at most, each cached 15 minutes.")


def _query(v: Any) -> str:
    q = _str(v, "query")
    if len(q) < 2 or len(q) > 200:
        raise _invalid("query", "query: da 2 a 200 caratteri")
    return q


def _language(v: Any) -> str | None:
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    if not isinstance(v, str) or not _LANGUAGE.match(v.strip().lower()):
        raise _invalid("language", "language: una lingua in inglese, es. \"english\", "
                                   "\"italian\"")
    return v.strip().lower()


NEWS_RSS_SOURCE = "RSS (CoinDesk, Cointelegraph)"
NEWS_RSS_NOTE = (
    "GDELT non disponibile (`gdelt_unavailable`): these are the articles of the free RSS feeds "
    "already used by SMTrading (CoinDesk, Cointelegraph: mostly crypto and finance news) whose "
    "title or summary hold every word of the query, newest first; no tone, no language or "
    "country. Fewer and narrower than GDELT: an empty list means the feeds had nothing on it, "
    "not that the world had no news. A context, never an order signal by itself. Cached 15 "
    "minutes.")
NEWS_RSS_TTL_S = 900


class _RssBusy(Exception):
    pass


async def _rss_news(ctx: ToolCtx, q: str, n_days: int, n: int) -> list[dict] | None:
    """GDELT's fallback: the rssnews connector's feeds searched by words. None when the
    connector is off, over its rate limit or the feeds do not answer (GDELT's error stands)."""
    from smtrading.connectors.models import Connector
    from smtrading.marketdata import quota, served
    from smtrading.marketdata.providers.rssnews import RssNewsProvider
    from smtrading.marketdata.ratelimit import acquire

    name = RssNewsProvider.name
    conn = await ctx.session.get(Connector, name)  # before the cap: never cancelled
    if conn is None or not conn.enabled:
        return None
    since = _now() - timedelta(days=n_days)
    rate = conn.rate_limit_per_min or RssNewsProvider.default_rate_limit_per_min

    async def load() -> list[dict]:
        try:
            admitted = await acquire(ctx.redis, name, rate)
        except Exception:  # noqa: BLE001 - Redis down: the read goes ahead
            admitted = True
        if not admitted:
            raise _RssBusy
        await quota.count(ctx.redis, name, 1)
        try:
            async with gateway.client_factory() as http:
                items = await RssNewsProvider({}, http).search(q, n, since)
        except Exception:
            await served.record(ctx.redis, name, str(Capability.news), False)
            raise
        await served.record(ctx.redis, name, str(Capability.news), True)
        storico_dati.keep_news(name, items)  # the «storico dei dati»: no I/O here, never raises
        return [{"title": i.headline, "url": i.url, "domain": i.source, "language": None,
                 "country": None, "seen_at": i.ts.strftime("%Y-%m-%dT%H:%M:%SZ")}
                for i in items]

    key = f"ds:gdelt:rss:{n_days}:{n}:{q.lower()}"
    try:
        return await asyncio.wait_for(cache_json(ctx.redis, key, NEWS_RSS_TTL_S, load),
                                      RSS_CAP_S)
    except Exception:
        log.warning("get_news_world: RSS fallback failed", exc_info=True)
        return None


async def _classified(ctx: ToolCtx, provider: str, articles: list[dict]) -> list[dict]:
    """Each article (title, url, domain, seen_at) with the local model's `classificazione` when it has read the
    story SMTrading kept for it; the cached list itself is never changed."""
    cards = await news_agenti.by_rows(ctx.session, [
        storico_dati.news_row(provider, a.get("title"), a.get("url"), a.get("domain"), a.get("seen_at"))
        if isinstance(a, dict) else None for a in articles])
    return [{**a, news_agenti.FIELD: c} if c is not None else a for a, c in zip(articles, cards, strict=True)]


async def _news_world(ctx: ToolCtx, query: Any, days: Any, limit: Any, language: Any) -> dict:
    """GDELT; when it does not answer (it throttles whole addresses), the RSS feeds."""
    q = _query(query)
    n_days = _int(days, "days", 3, MAX_DAYS)
    n = _int(limit, "limit", 20, MAX_ARTICLES)
    lang = _language(language)
    try:
        out = await _capped(ctx, "gdelt", f"gdelt:{q}|{n_days}|{n}|{lang}",
                            lambda src: src.search(q, n_days, n, lang), NEWS_CAP_S)
    except SMTError as e:
        if e.code != ErrorCode.PROVIDER_UNAVAILABLE:
            raise
        articles = await _rss_news(ctx, q, n_days, n)
        if articles is None:
            raise
        return {"source": NEWS_RSS_SOURCE, "query": q, "language": lang, "days": n_days,
                "count": len(articles), "articles": await _classified(ctx, "rssnews", articles), "tone": None,
                "gdelt_unavailable": e.message, "note": NEWS_RSS_NOTE}
    return {"source": "GDELT", "query": q, "language": lang, "days": n_days,
            "count": len(out["articles"]), **out, "articles": await _classified(ctx, "gdelt", out["articles"]),
            "attribution": gdelt.ATTRIBUTION,
            "note": NEWS_WORLD_NOTE}


# ---- get_predictions ---------------------------------------------------------------------

# source id -> (connector, module, display name), in the answer's order
PREDICTION_SOURCES = {"kalshi": ("kalshi", kalshi, "Kalshi"),
                      "polymarket": ("polymarket", polymarket, "Polymarket")}
MAX_PREDICTIONS = 15
PREDICTIONS_NOTE = (
    "probabilità implicite dai prezzi, non previsioni certe. `probability_pct`: the implied "
    "probability of YES (of `outcome` when present) from the market prices: the mid of the "
    "best bid and ask (`price_basis` mid), or the last traded price when the spread is wide "
    "(last). `volume_24h` in `volume_unit` (Kalshi: contracts, Polymarket: USD); markets by "
    "volume, the sources in turn, at most 5 of one event. Context for risk and scenarios, "
    "never an order signal by itself; cite the attribution of a source you use.")


def _topic(v: Any) -> str:
    t = v.strip().lower() if isinstance(v, str) else None
    if t not in PREDICTION_TOPICS:
        raise _invalid("topic", "topic: uno tra " + ", ".join(PREDICTION_TOPICS))
    return t


def _prediction_sources(v: Any) -> tuple[str, ...]:
    if v is None or (isinstance(v, str) and v.strip().lower() in ("", "both")):
        return tuple(PREDICTION_SOURCES)
    if not isinstance(v, str) or v.strip().lower() not in PREDICTION_SOURCES:
        raise _invalid("source", "source: kalshi, polymarket o both (predefinito)")
    return (v.strip().lower(),)


def _alternate(lists: list[list[dict]], limit: int) -> list[dict]:
    """One market of each source in turn (each list already by volume), at most `limit`."""
    out: list[dict] = []
    for i in range(max((len(x) for x in lists), default=0)):
        out += [x[i] for x in lists if i < len(x)]
    return out[:limit]


def _prediction_spec(sid: str, topic: str) -> Spec:
    name, mod, label = PREDICTION_SOURCES[sid]
    base = {"source": label, "attribution": mod.ATTRIBUTION}
    return base, name, f"{name}:{topic}", lambda s: s.markets(topic, MAX_PREDICTIONS)


async def _predictions(ctx: ToolCtx, topic: Any, source: Any) -> dict:
    t = _topic(topic)
    wanted = _prediction_sources(source)
    sections = await _run_sections(ctx, [_prediction_spec(sid, t) for sid in wanted])
    for s in sections:
        s.setdefault("markets", [])
    sections = _sections_or_raise(sections)
    markets = _alternate([s["markets"] for s in sections], MAX_PREDICTIONS)
    out: dict[str, Any] = {
        "as_of": _now(), "topic": t, "topic_description": PREDICTION_TOPICS[t],
        "count": len(markets), "markets": markets,
        "sources": [{"source": s["source"], "status": s["status"],
                     **({"message": s["message"]} if "message" in s else {}),
                     "count": len(s["markets"]), "attribution": s["attribution"]}
                    for s in sections],
        "note": PREDICTIONS_NOTE}
    down = [s for s in sections if s["status"] != "ok"]
    if down:
        out["missing"] = "; ".join(f"manca {s['source']}: {s['message']}" for s in down)
    return out


def register(mcp: MCPServer) -> None:
    @mcp.tool(structured_output=False)
    async def get_economic_calendar(
        currency: str | None = None, min_importance: str | None = "low",
        from_date: str | None = None, to_date: str | None = None,
    ) -> CallToolResult:
        """This week's economic calendar (ForexFactory): event, currency, time (UTC and Rome),
        importance low|medium|high (also holiday/none), forecast and previous; a released
        high-importance USD/EUR event may carry `esito` {uscito, come_scritto, rispetto_attese
        sopra|sotto|in_linea (computed against forecast), pressione_tassi, lettura} read by
        SMTrading's local model in the news after the release, or with `fonte` (US: FRED's
        official series, all by code). Filters:
        `currency` ("USD" or "USD,EUR"), `min_importance` (default low = all), `from_date` /
        `to_date` (ISO dates inside the current week). Read at most once an hour. Read only.
        PROVIDER_UNAVAILABLE when the calendar cannot be read."""
        params = {"currency": currency, "min_importance": min_importance,
                  "from_date": from_date, "to_date": to_date}
        return await run_tool("get_economic_calendar", params, lambda ctx: _economic_calendar(
            ctx, currency, min_importance, from_date, to_date))

    @mcp.tool(structured_output=False)
    async def get_company_filings(
        symbol: str, forms: list[str] | None = None, limit: int | str | None = 20,
    ) -> CallToolResult:
        """Official filings of a US-listed company from SEC EDGAR, newest first (default
        forms 8-K, 10-Q, 10-K, 4, and 20-F/6-K for foreign issuers; `limit` 1-50, default
        20): form, filed date, title, 8-K items, link. Plus key financial facts from the
        structured data: revenue, net income, diluted EPS, operating cash flow (latest
        quarter and fiscal year), assets, liabilities, equity, cash, long-term debt, shares
        outstanding. Read only. SYMBOL_NOT_FOUND for non-US symbols; PROVIDER_UNAVAILABLE
        when EDGAR does not answer."""
        params = {"symbol": symbol, "forms": forms, "limit": limit}
        return await run_tool("get_company_filings", params,
                              lambda ctx: _company_filings(ctx, symbol, forms, limit))

    @mcp.tool(structured_output=False)
    async def get_macro(region: str | None = None) -> CallToolResult:
        """Macro picture from a fixed list of series, each with latest value, date, previous
        value and change. `region` us (FRED: Fed funds, Treasury 2y/10y and curve slope,
        10y breakeven inflation, CPI and core CPI on a year, unemployment, payrolls, jobless
        claims, St. Louis Fed financial stress), euro (ECB: key rates, €STR, AAA curve 2y/10y,
        10y yields of DE/IT/FR/ES and spreads vs DE, HICP and core; Eurostat: HICP on a year,
        GDP on the previous quarter and unemployment of DE, IT, FR and the euro area);
        omitted: both, as `sections` with a `status` each (the US part needs the FRED key:
        «non configurato» otherwise). Carries the sources' required attributions. Read only."""
        return await run_tool("get_macro", {"region": region}, lambda ctx: _macro(ctx, region))

    @mcp.tool(structured_output=False)
    async def get_sentiment(
        symbol: str | None = None, parts: list[str] | str | None = None,
        days: int | str | None = 5,
    ) -> CallToolResult:
        """Market sentiment and positioning, as `sections` with a `status` each: fear_greed
        (alternative.me crypto Fear & Greed index 0-100, latest, change, history),
        short_volume (FINRA Reg SHO daily short volume and short ratio of a US `symbol`, the
        last published days; only with `symbol`), positioning (CFTC Commitments of Traders,
        weekly: speculators' and commercials' net positions on EUR, JPY, GBP, gold, WTI
        crude, S&P 500 e-mini and 10y Treasury note futures), vix (Cboe VIX daily closes,
        change, one-year low/high/percentile). `parts`: a subset of those names (default all,
        short_volume only with a symbol); `days` 1-30 (default 5; short volume at most 10).
        Each section carries its required attribution. Read only."""
        params = {"symbol": symbol, "parts": parts, "days": days}
        return await run_tool("get_sentiment", params,
                              lambda ctx: _sentiment(ctx, symbol, parts, days))

    @mcp.tool(structured_output=False)
    async def get_news_world(
        query: str, days: int | str | None = 3, limit: int | str | None = 20,
        language: str | None = None,
    ) -> CallToolResult:
        """World news from GDELT about a company, a country or a keyword (`query`, 2-200
        characters; phrases in double quotes), over the last `days` (1-30, default 3):
        articles newest first (title, link, site, language, country, seen_at; `limit` 1-50,
        default 20) and the average tone of the coverage (below 0 = negative). `language`:
        a source language in English, e.g. "english", "italian". One search every 5 seconds
        at most, cached 15 minutes. Carries GDELT's attribution. An article the local model
        has read carries `classificazione` (as in get_news, with riassunto, titoli,
        fatto_id and n_fonti: its opinion, verify the headline). Read only."""
        params = {"query": query, "days": days, "limit": limit, "language": language}
        return await run_tool("get_news_world", params,
                              lambda ctx: _news_world(ctx, query, days, limit, language))

    @mcp.tool(structured_output=False)
    async def get_predictions(topic: str, source: str | None = "both") -> CallToolResult:
        """Prediction markets (Kalshi, Polymarket): the implied probability of the coming
        macro and market outcomes, from the market prices. `topic`: fed (Fed rate decisions
        at the next meetings), inflazione (US CPI, core CPI, PCE), lavoro (US payrolls,
        unemployment, jobless claims), recessione (US recession), crescita (US GDP growth),
        mercati (S&P 500 and Nasdaq-100 year-end ranges, the world's largest company).
        `source`: kalshi, polymarket or both (default). Up to 15 markets: question (original
        text), source, probability_pct of YES (mid of bid/ask, else last price), volume_24h,
        close_date, url; `sources` with a `status` and the attribution of each (one off or
        down is named in `missing`, the other still answers). Implied probabilities, not
        certain forecasts; cached 15 minutes. Read only."""
        params = {"topic": topic, "source": source}
        return await run_tool("get_predictions", params,
                              lambda ctx: _predictions(ctx, topic, source))
