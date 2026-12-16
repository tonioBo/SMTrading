"""The data-source tools on the live fixture server (get_economic_calendar,
get_company_filings, get_macro, get_sentiment, get_news_world, get_predictions): the sources are fakes (an httpx MockTransport serving
trimmed copies of the real answers), the connectors real rows, the health written."""

import asyncio
import json
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.agents.models import McpAuditLog
from smtrading.common.config import get_settings
from smtrading.common.db import make_engine
from smtrading.connectors.models import Connector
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
from smtrading.informazioni.models import EsitoMacro
from smtrading.marketdata.providers import rssnews
from smtrading.mcp import tools_datasources
from smtrading.seed import run_seed

FIX = Path(__file__).parents[1] / "fixtures" / "datasources"
NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
KEY = "0123456789abcdef0123456789abcdef"
TOOLS = ("get_economic_calendar", "get_company_filings", "get_macro", "get_sentiment",
         "get_news_world", "get_predictions")
@pytest.fixture(autouse=True)
def _ecb_no_waits(monkeypatch):
    monkeypatch.setattr(ecb, "MIN_INTERVAL_S", 0.0)
    monkeypatch.setattr(ecb.Ecb, "_next_slot", 0.0)


ECB_FILES = {"FM": "ecb_key_rates.csv", "EST": "ecb_estr.csv", "YC": "ecb_yield_curve.csv",
             "IRS": "ecb_long_rates.csv", "HICP": "ecb_hicp.csv"}
ESTAT_FILES = {"prc_hicp_minr": "eurostat_hicp.json", "namq_10_gdp": "eurostat_gdp.json",
               "une_rt_m": "eurostat_unemployment.json"}
FINRA_DAYS = ("20261130", "20261127", "20261125")


def _rss(*items: tuple[str, str, str]) -> str:
    body = "".join(f"<item><title>{t}</title><link>{link}</link><pubDate>{pub}</pubDate>"
                   f"<description>{t}</description></item>" for t, link, pub in items)
    return ('<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel>'
            f"<title>x</title>{body}</channel></rss>")


RSS_COINDESK = _rss(
    ("ECB holds rates as euro zone inflation cools", "https://www.coindesk.com/a",
     "Mon, 30 Nov 2026 10:00:00 +0000"),
    ("Bitcoin slips after ECB decision", "https://www.coindesk.com/b",
     "Tue, 01 Dec 2026 08:00:00 +0000"),
    ("ECB old story", "https://www.coindesk.com/old", "Mon, 16 Nov 2026 08:00:00 +0000"))
RSS_COINTELEGRAPH = _rss(
    ("Solana fees rise", "https://cointelegraph.com/c", "Tue, 01 Dec 2026 07:00:00 +0000"))


class Sources:
    """The fake internet of the data sources; `down` lists URL prefixes answering 503,
    `throttled` those answering 429."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.down: set[str] = set()
        self.throttled: set[str] = set()

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = str(request.url)
        if any(url.startswith(p) for p in self.down):
            return httpx.Response(503, text="busy")
        if any(url.startswith(p) for p in self.throttled):
            return httpx.Response(429, text="Please limit requests to one every 5 seconds")
        if url.startswith(rssnews.COINDESK_URL):
            return httpx.Response(200, text=RSS_COINDESK)
        if url.startswith(rssnews.COINTELEGRAPH_URL):
            return httpx.Response(200, text=RSS_COINTELEGRAPH)
        if url.startswith(ff.URL):
            return httpx.Response(200, text=(FIX / "ff_calendar_thisweek.json").read_text())
        if url.startswith(sec_edgar.TICKERS_URL):
            return httpx.Response(200, text=(FIX / "sec_company_tickers.json").read_text())
        if url.startswith("https://data.sec.gov/submissions/CIK0000320193"):
            return httpx.Response(200, text=(FIX / "sec_submissions_AAPL.json").read_text())
        if url.startswith("https://data.sec.gov/api/xbrl/companyfacts/CIK0000320193"):
            return httpx.Response(200, text=(FIX / "sec_companyfacts_AAPL.json").read_text())
        if url.startswith(fred.OBSERVATIONS_URL):
            return httpx.Response(200, text=(FIX / "fred_observations_DGS10.json").read_text())
        for flow, name in ECB_FILES.items():
            if url.startswith(f"{ecb.BASE_URL}/{flow}/"):
                return httpx.Response(200, text=(FIX / name).read_text())
        for ds, name in ESTAT_FILES.items():
            if url.startswith(f"{eurostat.BASE_URL}/{ds}?"):
                return httpx.Response(200, text=(FIX / name).read_text())
        if url.startswith(feargreed.URL):
            return httpx.Response(200, text=(FIX / "feargreed_fng.json").read_text())
        if url.startswith(finra.BASE_URL):
            day = url.rsplit("CNMSshvol", 1)[1][:8]
            if day in FINRA_DAYS:
                return httpx.Response(200, text=(FIX / f"finra_CNMSshvol{day}.txt").read_text())
            return httpx.Response(403, text="<Error><Code>AccessDenied</Code></Error>")
        if url.startswith(cftc.URL):
            return httpx.Response(200, text=(FIX / "cftc_cot_legacy.json").read_text())
        if url.startswith(cboe.URL):
            return httpx.Response(200, text=(FIX / "cboe_VIX_History.csv").read_text())
        if url.startswith(gdelt.URL):
            mode = request.url.params["mode"]
            name = "gdelt_artlist.json" if mode == "artlist" else "gdelt_timelinetone.json"
            return httpx.Response(200, text=(FIX / name).read_text())
        if url.startswith(kalshi.EVENTS_URL):
            if request.url.params["series_ticker"] == "KXFEDDECISION":
                return httpx.Response(
                    200, text=(FIX / "kalshi_events_KXFEDDECISION.json").read_text())
            return httpx.Response(200, json={"events": [], "cursor": ""})
        if url.startswith(polymarket.EVENTS_URL):
            return httpx.Response(
                200, text=(FIX / "polymarket_events_fed-rates.json").read_text())
        if url.startswith(polymarket.SEARCH_URL):
            return httpx.Response(
                200, text=(FIX / "polymarket_search_recession.json").read_text())
        return httpx.Response(404, text="not found")


@pytest.fixture
async def env(mcp_server, mcp_call, monkeypatch):
    engine = make_engine(mcp_server.db_url)
    async with AsyncSession(engine, expire_on_commit=False) as s:
        await run_seed(s)
        await s.commit()
    await engine.dispose()
    sources = Sources()
    monkeypatch.setattr(gateway, "client_factory",
                        lambda: httpx.AsyncClient(transport=httpx.MockTransport(sources.handler)))
    monkeypatch.setattr(tools_datasources, "_now", lambda: NOW)
    monkeypatch.delenv("SMT_FRED_API_KEY", raising=False)
    get_settings.cache_clear()
    ff.ForexFactory.reset_process_state()
    sec_edgar.SecEdgar.reset_process_state()
    monkeypatch.setattr(gdelt, "MIN_INTERVAL_S", 0.05)
    gdelt.Gdelt.reset_process_state()
    import redis.asyncio as aioredis
    r = aioredis.from_url(get_settings().redis_url)
    for pattern in ("ds:*", "rl:*"):
        async for k in r.scan_iter(pattern):
            await r.delete(k)
    await r.aclose()

    async def call(tool, args=None):
        return await mcp_call(mcp_server.url, mcp_server.token, tool, args or {})

    async def connector(name):
        eng = make_engine(mcp_server.db_url)
        async with AsyncSession(eng) as s:
            c = await s.get(Connector, name)
        await eng.dispose()
        return c

    async def set_enabled(name, on):
        eng = make_engine(mcp_server.db_url)
        async with AsyncSession(eng) as s:
            await s.execute(update(Connector).where(Connector.name == name).values(enabled=on))
            await s.commit()
        await eng.dispose()

    yield {"call": call, "sources": sources, "connector": connector, "set_enabled": set_enabled,
           "db_url": mcp_server.db_url}
    ff.ForexFactory.reset_process_state()


async def test_listed(mcp_server, mcp_list_tools):
    names = set(await mcp_list_tools(mcp_server.url, mcp_server.token))
    assert set(TOOLS) <= names


async def test_economic_calendar(env):
    engine = make_engine(env["db_url"])
    async with async_sessionmaker(engine)() as s:  # 16/12: what came out, read by the job `informazioni`
        s.add(EsitoMacro(chiave="USD|Non-Farm Employment Change|2026-12-04T13:30:00Z",
                         evento="Non-Farm Employment Change", valuta="USD",
                         ora=datetime(2026, 12, 4, 13, 30, tzinfo=UTC), consenso="50K", esito="ok", uscito="64K",
                         uscito_testo="64,000", rispetto_attese="sopra", pressione_tassi="rialzo",
                         lettura="Lavoro più forte del previsto."))
        await s.commit()
    await engine.dispose()
    err, out = await env["call"]("get_economic_calendar",
                                 {"currency": "USD", "min_importance": "high"})
    assert not err, out
    assert out["source"] == "ForexFactory" and out["week"] == {"from": "2026-11-29",
                                                               "to": "2026-12-05"}
    assert out["count"] == len(out["events"]) >= 1
    assert all(e["currency"] == "USD" and e["importance"] == "high" for e in out["events"])
    nfp = next(e for e in out["events"] if e["title"] == "Non-Farm Employment Change")
    assert nfp["time_utc"] == "2026-12-04T13:30:00Z" and nfp["time_rome"].startswith("2026-12-04T14:30")
    assert nfp["esito"] == {"uscito": "64K", "come_scritto": "64,000", "rispetto_attese": "sopra",
                            "pressione_tassi": "rialzo", "lettura": "Lavoro più forte del previsto."}
    assert all("esito" not in e for e in out["events"] if e is not nfp)
    assert out["stale"] is False and "actual figure" in out["note"]
    err, out = await env["call"]("get_economic_calendar",
                                 {"from_date": "2026-12-01", "to_date": "2026-12-01"})
    assert not err and all(e["time_rome"].startswith("2026-12-01") for e in out["events"])
    reads = [r for r in env["sources"].requests if str(r.url).startswith(ff.URL)]
    assert len(reads) == 1  # read once, then the copy
    assert (await env["connector"]("forexfactory")).health_status == "ok"


async def test_economic_calendar_validation(env):
    for args, field in (({"min_importance": "huge"}, "min_importance"),
                        ({"currency": "DOLLARI"}, "currency"),
                        ({"from_date": "2026-12-10"}, "from_date"),
                        ({"from_date": "2026-12-03", "to_date": "2026-12-02"}, "from_date")):
        err, out = await env["call"]("get_economic_calendar", args)
        assert err and out["code"] == "INVALID_ORDER" and out["details"]["field"] == field, args
    assert env["sources"].requests == []


async def test_disabled_source(env):
    await env["set_enabled"]("forexfactory", False)
    err, out = await env["call"]("get_economic_calendar")
    assert err and out["code"] == "PROVIDER_UNAVAILABLE" and "disattivata" in out["message"]
    assert out["details"] == {"source": "forexfactory", "reason": "disabled"}
    assert env["sources"].requests == []


async def test_company_filings(env):
    err, out = await env["call"]("get_company_filings", {"symbol": "aapl", "limit": 4})
    assert not err, out
    assert out["source"] == "SEC EDGAR" and out["cik"] == 320193 and out["name"] == "Apple Inc."
    assert len(out["filings"]) == 4 and out["filings"][0]["form"] == "4"
    assert out["filings"][0]["link"].startswith("https://www.sec.gov/Archives/edgar/data/320193/")
    assert out["facts"]["revenue"]["year"]["value"] == "478834000000"
    assert "CIK=0000320193" in out["company_page"]
    sec_reqs = [r for r in env["sources"].requests if "sec.gov" in str(r.url)]
    assert sec_reqs and all(r.headers["user-agent"] == get_settings().sec_user_agent
                            for r in sec_reqs)
    err, out = await env["call"]("get_company_filings", {"symbol": "AAPL", "forms": ["10-k"],
                                                         "limit": 5})
    assert not err and [f["form"] for f in out["filings"]] == ["10-K"]
    assert (await env["connector"]("sec_edgar")).health_status == "ok"


async def test_company_filings_errors(env):
    err, out = await env["call"]("get_company_filings", {"symbol": "ENI.MI"})
    assert err and out["code"] == "SYMBOL_NOT_FOUND"
    # a string is now a one-form list (tolerant arguments): a number is still refused
    err, out = await env["call"]("get_company_filings", {"symbol": "AAPL", "forms": 7})
    assert err and out["code"] == "INVALID_ORDER" and out["details"]["field"] == "forms"
    env["sources"].down.add("https://data.sec.gov/submissions/")
    err, out = await env["call"]("get_company_filings", {"symbol": "AAPL"})
    assert err and out["code"] == "PROVIDER_UNAVAILABLE" and "SEC EDGAR" in out["message"]
    c = await env["connector"]("sec_edgar")
    assert c.health_status == "error" and c.last_error == "HTTP 503"


async def test_macro_without_fred_key(env):
    err, out = await env["call"]("get_macro")
    assert not err, out
    us, euro, countries = out["sections"]
    assert us["region"] == "us" and us["status"] == "non configurato"
    assert "SMT_FRED_API_KEY" in us["message"] and us["series"] == []
    assert "not endorsed or certified by the Federal Reserve Bank of St. Louis" in us["attribution"]
    assert euro["status"] == "ok" and euro["source"] == "BCE" and "ECB" in euro["attribution"]
    assert {s["id"] for s in euro["series"]} >= {"ECB_DFR", "ESTR", "IT_DE_10Y", "EA_HICP"}
    assert countries["region"] == "euro" and countries["source"] == "Eurostat"
    assert countries["status"] == "ok" and "Eurostat" in countries["attribution"]
    by = {x["id"]: x for x in countries["series"]}
    assert by["HICP_IT"]["value"] == "5.6" and by["UNEMP_EA"]["value"] == "6.5"
    assert (await env["connector"]("eurostat")).health_status == "ok"
    assert not [r for r in env["sources"].requests if "stlouisfed" in str(r.url)]
    err, out = await env["call"]("get_macro", {"region": "us"})
    assert err and out["code"] == "PROVIDER_UNAVAILABLE" and "non configurato" in out["message"]
    assert out["details"]["reason"] == "not_configured"
    assert (await env["connector"]("fred")).health_status == "unknown"  # never «error»
    err, out = await env["call"]("get_macro", {"region": "asia"})
    assert err and out["code"] == "INVALID_ORDER"


async def test_macro_slow_source_is_lento_not_a_timeout(env, monkeypatch):
    """03/12/2026: a cold get_macro took 27.6 s and Paperclip dropped the agent's whole MCP
    connection. A source slower than the cap is «lento» and fills the cache meanwhile."""
    monkeypatch.setattr(tools_datasources, "SECTION_CAP_S", 0.5)
    sources = env["sources"]

    async def slow(request):
        if str(request.url).startswith(eurostat.BASE_URL):
            await asyncio.sleep(2.0)
        return sources.handler(request)

    monkeypatch.setattr(gateway, "client_factory",
                        lambda: httpx.AsyncClient(transport=httpx.MockTransport(slow)))
    t0 = time.monotonic()
    err, out = await env["call"]("get_macro", {"region": "euro"})
    assert time.monotonic() - t0 < 1.8, "waited for the slow source"
    assert not err, out
    by = {s["source"]: s for s in out["sections"]}
    assert by["BCE"]["status"] == "ok" and by["BCE"]["series"]
    assert by["Eurostat"]["status"] == "lento: riprova tra poco"
    assert "riprova tra poco" in by["Eurostat"]["message"] and by["Eurostat"]["series"] == []
    await asyncio.sleep(2.5)  # the read went on in the background
    err, out = await env["call"]("get_macro", {"region": "euro"})
    assert not err and [s["status"] for s in out["sections"]] == ["ok", "ok"]
    estat = [r for r in sources.requests if str(r.url).startswith(eurostat.BASE_URL)]
    assert len(estat) == len(eurostat.INDICATORS)  # read once, then the cache
    assert (await env["connector"]("eurostat")).health_status == "ok"


async def test_macro_with_fred_key_never_shows_it(env, monkeypatch):
    monkeypatch.setenv("SMT_FRED_API_KEY", KEY)
    get_settings.cache_clear()
    err, out = await env["call"]("get_macro", {"region": "us"})
    assert not err, out
    (us,) = out["sections"]
    assert us["status"] == "ok" and len(us["series"]) == len(fred.SERIES)
    assert next(s for s in us["series"] if s["id"] == "DGS10")["value"] == "4.02"
    assert "VIX" in us["excluded"]
    assert KEY not in json.dumps(out)
    fred_reqs = [r for r in env["sources"].requests if "stlouisfed" in str(r.url)]
    assert fred_reqs and all(r.url.params["api_key"] == KEY for r in fred_reqs)
    eng = make_engine(env["db_url"])
    async with AsyncSession(eng) as s:
        rows = (await s.execute(McpAuditLog.__table__.select().where(
            McpAuditLog.method == "get_macro"))).all()
    await eng.dispose()
    assert rows and all(KEY not in json.dumps(r._mapping["params"]) for r in rows)
    c = await env["connector"]("fred")
    assert c.health_status == "ok" and KEY not in (c.last_error or "")


async def test_macro_euro_keeps_ecb_when_eurostat_is_off(env):
    await env["set_enabled"]("eurostat", False)
    err, out = await env["call"]("get_macro", {"region": "euro"})
    assert not err, out
    ecb_part, countries = out["sections"]
    assert ecb_part["status"] == "ok" and countries["status"] == "disattivata"


async def test_sentiment(env):
    err, out = await env["call"]("get_sentiment", {"symbol": "aapl", "days": 3})
    assert not err, out
    by = {s["part"]: s for s in out["sections"]}
    assert list(by) == ["fear_greed", "short_volume", "positioning", "vix"]
    assert all(s["status"] == "ok" for s in out["sections"]), out
    fg = by["fear_greed"]
    assert fg["source"] == "alternative.me" and fg["value"] == 12 and len(fg["history"]) == 3
    assert "alternative.me" in fg["attribution"]
    sv = by["short_volume"]
    assert sv["source"] == "FINRA" and sv["symbol"] == "AAPL"
    assert [d["date"] for d in sv["days"]] == ["2026-11-30", "2026-11-27", "2026-11-25"]
    assert "non-commercial" in sv["attribution"]
    pos = by["positioning"]
    assert pos["source"] == "CFTC" and pos["report_date"] == "2026-11-24"
    assert {m["id"] for m in pos["markets"]} == {m.id for m in cftc.MARKETS}
    vix = by["vix"]
    assert vix["source"] == "Cboe" and vix["value"] == "21.96" and len(vix["closes"]) == 3
    assert "never an order signal" in out["note"]
    for name in ("feargreed", "finra", "cftc", "cboe"):
        assert (await env["connector"](name)).health_status == "ok", name


async def test_sentiment_parts_and_validation(env):
    err, out = await env["call"]("get_sentiment")
    assert not err and [s["part"] for s in out["sections"]] == ["fear_greed", "positioning",
                                                                "vix"]
    err, out = await env["call"]("get_sentiment", {"parts": ["vix"]})
    assert not err and [s["part"] for s in out["sections"]] == ["vix"]
    err, out = await env["call"]("get_sentiment", {"symbol": "ENI.MI"})
    assert not err
    sv = next(s for s in out["sections"] if s["part"] == "short_volume")
    assert sv["status"] == "non applicabile" and "USA" in sv["message"]
    err, out = await env["call"]("get_sentiment", {"symbol": "ENI.MI", "parts": ["short_volume"]})
    assert err and out["code"] == "SYMBOL_NOT_FOUND"
    for args, field in (({"parts": ["umore"]}, "parts"), ({"parts": ["short_volume"]}, "symbol"),
                        ({"days": 0}, "days"), ({"days": 31}, "days")):
        err, out = await env["call"]("get_sentiment", args)
        assert err and out["code"] == "INVALID_ORDER" and out["details"]["field"] == field, args


async def test_sentiment_disabled_source(env):
    await env["set_enabled"]("cboe", False)
    err, out = await env["call"]("get_sentiment", {"parts": ["vix"]})
    assert err and out["code"] == "PROVIDER_UNAVAILABLE" and out["details"]["reason"] == "disabled"
    err, out = await env["call"]("get_sentiment")
    assert not err
    by = {s["part"]: s for s in out["sections"]}
    assert by["vix"]["status"] == "disattivata" and by["fear_greed"]["status"] == "ok"
    assert not [r for r in env["sources"].requests if str(r.url).startswith(cboe.URL)]


async def test_news_world(env):
    err, out = await env["call"]("get_news_world", {"query": "Apple", "days": 3, "limit": 2,
                                                    "language": "English"})
    assert not err, out
    assert out["source"] == "GDELT" and out["count"] == 2 and len(out["articles"]) == 2
    assert out["articles"][0]["seen_at"] == "2026-12-01T11:30:00Z"
    assert out["tone"]["points"] == 12 and "GDELT" in out["attribution"]
    reqs = [r for r in env["sources"].requests if str(r.url).startswith(gdelt.URL)]
    assert [r.url.params["mode"] for r in reqs] == ["artlist", "timelinetone"]
    assert reqs[0].url.params["query"] == "Apple sourcelang:english"
    assert (await env["connector"]("gdelt")).health_status == "ok"
    for args, field in (({"query": " "}, "query"), ({"query": "x" * 201}, "query"),
                        ({"query": "Apple", "days": 31}, "days"),
                        ({"query": "Apple", "limit": 51}, "limit"),
                        ({"query": "Apple", "language": "it-IT!"}, "language")):
        err, out = await env["call"]("get_news_world", args)
        assert err and out["code"] == "INVALID_ORDER" and out["details"]["field"] == field, args


async def test_news_world_falls_back_to_rss_when_gdelt_refuses(env):
    """GDELT answers 429 to this address: the RSS feeds answer instead, GDELT is not asked
    again during its cooldown and its connector is «limitato», not red."""
    env["sources"].throttled.add(gdelt.URL)
    err, out = await env["call"]("get_news_world", {"query": "ECB", "days": 3})
    assert not err, out
    assert out["source"] == "RSS (CoinDesk, Cointelegraph)" and out["tone"] is None
    assert out["gdelt_unavailable"].startswith("GDELT non disponibile")
    assert [a["url"] for a in out["articles"]] == ["https://www.coindesk.com/b",
                                                   "https://www.coindesk.com/a"]
    assert out["count"] == 2 and out["articles"][0]["seen_at"] == "2026-12-01T08:00:00Z"
    gd = await env["connector"]("gdelt")
    assert gd.health_status == "limited" and "429" in gd.last_error
    asked = len([r for r in env["sources"].requests if str(r.url).startswith(gdelt.URL)])
    assert asked == 1
    err, out = await env["call"]("get_news_world", {"query": "Solana fees", "days": 3})
    assert not err and [a["url"] for a in out["articles"]] == ["https://cointelegraph.com/c"]
    assert len([r for r in env["sources"].requests
                if str(r.url).startswith(gdelt.URL)]) == asked  # cooldown: not asked


async def test_news_world_gdelt_unavailable_without_rss(env):
    env["sources"].throttled.add(gdelt.URL)
    await env["set_enabled"]("rssnews", False)
    err, out = await env["call"]("get_news_world", {"query": "ECB"})
    assert err and out["code"] == "PROVIDER_UNAVAILABLE"
    assert out["message"].startswith("GDELT non disponibile")


def _kalshi_requests(env):
    return [r for r in env["sources"].requests if str(r.url).startswith(kalshi.BASE_URL)]


async def test_predictions_kalshi_born_off(env):
    """Kalshi is born off (its terms): the default answer is Polymarket alone, saying so."""
    assert (await env["connector"]("kalshi")).enabled is False
    assert (await env["connector"]("polymarket")).enabled is True
    err, out = await env["call"]("get_predictions", {"topic": "fed"})
    assert not err, out
    assert out["topic"] == "fed" and "Fed" in out["topic_description"]
    assert out["count"] == len(out["markets"]) == 15
    assert {m["source"] for m in out["markets"]} == {"Polymarket"}
    first = out["markets"][0]
    assert first["probability_pct"] == "93.6" and first["volume_unit"] == "USD"
    assert first["url"].startswith("https://polymarket.com/event/")
    by = {s["source"]: s for s in out["sources"]}
    assert by["Kalshi"]["status"] == "disattivata" and by["Kalshi"]["count"] == 0
    assert by["Polymarket"]["status"] == "ok" and "Polymarket" in by["Polymarket"]["attribution"]
    assert "Kalshi" in out["missing"] and "disattivata" in out["missing"]
    assert out["note"].startswith("probabilità implicite dai prezzi, non previsioni certe")
    assert _kalshi_requests(env) == []
    assert (await env["connector"]("polymarket")).health_status == "ok"
    err, out = await env["call"]("get_predictions", {"topic": "fed", "source": "kalshi"})
    assert err and out["code"] == "PROVIDER_UNAVAILABLE"
    assert out["details"] == {"source": "kalshi", "reason": "disabled"}


async def test_predictions_both_sources_in_turn(env):
    await env["set_enabled"]("kalshi", True)
    err, out = await env["call"]("get_predictions", {"topic": "FED", "source": "both"})
    assert not err, out
    assert "missing" not in out and all(s["status"] == "ok" for s in out["sources"])
    assert [m["source"] for m in out["markets"][:4]] == ["Kalshi", "Polymarket"] * 2
    k = out["markets"][0]
    assert k["probability_pct"] == "5.5" and k["volume_unit"] == "contratti"
    assert k["url"] == "https://kalshi.com/markets/kxfeddecision"
    assert {s["source"]: s["count"] for s in out["sources"]} == {"Kalshi": 10,
                                                                 "Polymarket": 15}
    assert out["count"] == 15
    assert len(_kalshi_requests(env)) == len(kalshi.TOPICS_SERIES["fed"])
    for name in ("kalshi", "polymarket"):
        assert (await env["connector"](name)).health_status == "ok", name
    err, out = await env["call"]("get_predictions", {"topic": "fed"})
    assert not err and len(_kalshi_requests(env)) == len(kalshi.TOPICS_SERIES["fed"])  # cache


async def test_predictions_one_source_off_or_down(env):
    await env["set_enabled"]("kalshi", True)
    await env["set_enabled"]("polymarket", False)
    err, out = await env["call"]("get_predictions", {"topic": "fed"})
    assert not err, out
    assert {m["source"] for m in out["markets"]} == {"Kalshi"}
    assert "Polymarket" in out["missing"]
    await env["set_enabled"]("polymarket", True)
    env["sources"].down.add(kalshi.BASE_URL)
    err, out = await env["call"]("get_predictions", {"topic": "recessione"})
    assert not err, out
    by = {s["source"]: s for s in out["sources"]}
    assert by["Kalshi"]["status"] == "non disponibile" and "Kalshi" in out["missing"]
    assert [m["event"] for m in out["markets"]][:2] == ["US recession by end of 2026?",
                                                        "US recession by end of 2027?"]
    c = await env["connector"]("kalshi")
    assert c.health_status == "error" and c.last_error == "HTTP 503"
    env["sources"].down.add(polymarket.BASE_URL)
    err, out = await env["call"]("get_predictions", {"topic": "crescita"})
    assert err and out["code"] == "PROVIDER_UNAVAILABLE"  # both down: an error


async def test_predictions_validation(env):
    for args, field in (({"topic": "meteo"}, "topic"), ({"topic": ""}, "topic"),
                        ({"topic": "fed", "source": "betfair"}, "source")):
        err, out = await env["call"]("get_predictions", args)
        assert err and out["code"] == "INVALID_ORDER" and out["details"]["field"] == field, args
    assert env["sources"].requests == []
