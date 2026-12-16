"""Le cinque informazioni (16/12), the worker job: nothing with a switch off, without a model for the job (never
another job's model), with the master off (but internal dealing, read by code) or out of hours; rumours read only
for the news that look like one; macro releases checked in the news' text and compared with the consensus by code;
central banks' documents read with the previous one in front (robots.txt respected, off-policy ECB items skipped);
Form 4 read once; annual reports read once, names checked, tickers found; the reads the agents see."""

import json
import uuid
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path

import httpx
import pytest
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.brokers.models import BrokerLink
from smtrading.common.config import get_settings
from smtrading.common.db import make_engine
from smtrading.connectors.models import Connector
from smtrading.datasources import gateway
from smtrading.datasources.forexfactory import ForexFactory
from smtrading.datasources.sec_edgar import SecEdgar
from smtrading.informazioni import job as info_job
from smtrading.informazioni import servizio
from smtrading.informazioni.models import (
    EsitoMacro,
    Legame,
    LetturaLegami,
    NotaBanca,
    OperazioneInsider,
    VoceNotizia,
)
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.newsllm import agenti, settings
from smtrading.newsllm.models import NewsClassification, NewsText
from smtrading.portfolios.models import Portfolio
from smtrading.positions.models import Position
from smtrading.storico.dati_models import NewsRow

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "informazioni"
NOW = datetime(2026, 12, 16, 14, 0, tzinfo=UTC)  # 15:00 in Rome
MODEL = "gemma-4-12b-it"
ARCH = "https://www.sec.gov/Archives/edgar/data/320193"


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def _kind(body: dict) -> str:
    sys = body["messages"][0]["content"]
    for k, start in (("voci", "Leggi una notizia"), ("banche", "Leggi un documento di una banca"),
                     ("macro", "Leggi le notizie uscite"), ("legami", "Leggi un estratto di bilancio")):
        if sys.startswith(start):
            return k
    return "?"


def _submissions(rows: list[tuple[str, str, str, str]]) -> dict:
    """rows: (form, filed, accession, primary document)."""
    return {"cik": "320193", "filings": {"recent": {
        "form": [r[0] for r in rows], "filingDate": [r[1] for r in rows], "reportDate": [""] * len(rows),
        "accessionNumber": [r[2] for r in rows], "primaryDocument": [r[3] for r in rows],
        "items": [""] * len(rows), "primaryDocDescription": [""] * len(rows),
        "acceptanceDateTime": [""] * len(rows)}}}


@pytest.fixture
async def env(fresh_db, redis_url, monkeypatch):
    for k, v in (("DATABASE_URL", fresh_db), ("REDIS_URL", redis_url), ("MASTER_KEY", "test-master-key"),
                 ("ADMIN_EMAIL", "admin@example.com"), ("ADMIN_PASSWORD", "test-password")):
        monkeypatch.setenv(f"SMT_{k}", v)
    ForexFactory.reset_process_state()
    SecEdgar.reset_process_state()
    engine = make_engine(fresh_db)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    redis = Redis.from_url(redis_url)
    await redis.flushdb()
    calls: list[httpx.Request] = []
    llm: list[dict] = []
    replies: dict[str, list] = {"voci": [], "banche": [], "macro": [], "legami": []}
    web: dict[str, httpx.Response] = {}
    web_fn: dict = {}

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req)
        url = str(req.url)
        if req.url.path == "/v1/chat/completions":
            body = json.loads(req.content)
            llm.append(body)
            queue = replies[_kind(body)]
            r = queue.pop(0) if queue else "{}"
            if isinstance(r, Exception):
                raise r
            return httpx.Response(200, json={"choices": [{"message": {"content": r}}]})
        if req.url.path in ("/running", "/v1/models"):
            return httpx.Response(200, json={"running": [], "data": [{"id": MODEL}]})
        if url in web:
            return web[url]
        if req.url.host in web_fn:
            return web_fn[req.url.host](req)
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(404)

    monkeypatch.setattr(gateway, "client_factory",
                        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    async with sm() as s:
        (await s.get(Connector, "local_llm")).enabled = True
        s.add(Instrument(symbol="AAPL", name="Apple Inc.", asset_class=AssetClass.us_equity, market="NASDAQ",
                         currency="USD"))
        await s.flush()
        link = BrokerLink(name=f"L-{uuid.uuid4().hex[:8]}", kind="alpaca_live")
        s.add(link)
        await s.flush()
        p = Portfolio(name=f"P-{uuid.uuid4().hex[:6]}", code="REA", broker_link_id=link.id)
        s.add(p)
        await s.flush()
        s.add(Position(portfolio_id=p.id, symbol="AAPL", qty=D(10), avg_price=D(100)))
        await s.commit()

    class Env:
        pass

    e = Env()
    e.sm, e.redis, e.calls, e.llm, e.replies, e.web, e.web_fn = sm, redis, calls, llm, replies, web, web_fn

    async def on(*parts, model=MODEL):
        async with sm() as s:
            await settings.save_switches(s, dict.fromkeys(parts, True))
            if model:
                await settings.save_models(s, {p: model for p in parts if p in settings.JOBS})
            await s.commit()

    def job(t=NOW):
        return info_job.InformazioniJob(sm, redis, clock=Clock(t), ritmo_s=0)

    e.on, e.job = on, job
    yield e
    get_settings.cache_clear()  # a test may have set a key in the environment
    await redis.aclose()
    await engine.dispose()


async def _news(sm, title, *, at, text=None, symbols=(), grave=False, simbolo=None, titoli=None) -> int:
    async with sm() as s:
        n = NewsRow(link_key=uuid.uuid4().hex, title_key=uuid.uuid4().hex, title=title, provider="finnhub",
                    published_at=at, symbols=list(symbols), link=f"https://news.test/{uuid.uuid4().hex}")
        s.add(n)
        await s.flush()
        s.add(NewsClassification(news_id=n.id, version="r3|m", model="m", esito="ok", corrente=True,
                                 tipo="altro", direzione="neutra", simbolo=simbolo, grave_modello=grave,
                                 titoli=titoli, simboli=[t["simbolo"] for t in titoli or []],
                                 classified_at=at + timedelta(minutes=1)))
        if text:
            s.add(NewsText(news_id=n.id, testo=text, fonte="t", provider="finnhub"))
        await s.commit()
        return n.id


async def test_off_no_model_master_off_and_out_of_hours(env):
    assert await env.job().tick() == {p: "spento" for p in info_job.PARTI}
    await env.on("voci", "banche_centrali", model=None)
    out = await env.job().tick()
    assert out["voci"] == out["banche_centrali"] == "nessun modello scelto"
    async with env.sm() as s:
        await settings.save_models(s, {"documenti": MODEL})  # another job's model is never used
        (await s.get(Connector, "local_llm")).enabled = False
        await s.commit()
    await env.on("voci", model=MODEL)
    async with env.sm() as s:
        await settings.save_switches(s, {settings.MASTER: False})
        await s.commit()
    assert (await env.job().tick())["voci"] == "modello locale spento"
    night = datetime(2026, 12, 16, 20, 30, tzinfo=UTC)  # 21:30 in Rome
    assert await env.job(night).tick() == {}
    assert not env.calls and not env.llm
    async with env.sm() as s:
        st = await info_job.load_state(s)
    assert st["voci"]["esito"] == "modello locale spento" and st["legami"]["esito"] == "spento"


async def test_rumours_read_only_when_they_look_like_one(env):
    await env.on("voci", model="qwen4-35b-a3b-iq3")
    rumour = await _news(env.sm, "Halvern in talks to buy Corvane, people familiar with the matter said",
                         at=NOW - timedelta(hours=1))
    fact = await _news(env.sm, "Apple reports record quarterly revenue", at=NOW - timedelta(hours=1))
    old = await _news(env.sm, "Old rumour: buyout reportedly near", at=NOW - timedelta(days=5))
    env.replies["voci"].append('{"non_confermata": true, "motivo": "fonti anonime, nessuna conferma"}')
    out = await env.job().tick(solo=("voci",))
    assert out["voci"]["lette"] == 1 and out["voci"]["sospette"] == 1
    assert len(env.llm) == 1 and "Halvern" in env.llm[0]["messages"][-1]["content"]
    assert env.llm[0]["model"] == "qwen4-35b-a3b-iq3"
    async with env.sm() as s:
        rows = {r.news_id: r for r in await s.scalars(select(VoceNotizia))}
        cards = await agenti.by_news_ids(s, [rumour, fact])
    assert set(rows) == {rumour} and rows[rumour].non_confermata is True
    assert cards[rumour]["non_confermata"] is True and "fonti anonime" in cards[rumour]["motivo_voce"]
    assert "non_confermata" not in cards[fact]
    assert old not in rows
    # the next pass starts after the last one: nothing is asked again
    await env.job(NOW + timedelta(minutes=2)).tick(solo=("voci",))
    assert len(env.llm) == 1


async def test_rumour_model_unreachable_stops_and_retries(env):
    await env.on("voci")
    nid = await _news(env.sm, "Exclusive: Rivian weighs sale, sources say", at=NOW - timedelta(minutes=30))
    env.replies["voci"].append(httpx.ConnectError("refused"))
    out = await env.job().tick(solo=("voci",))
    assert out["voci"]["esito"] != "ok"
    env.replies["voci"].append('{"non_confermata": true, "motivo": "voce"}')
    await env.job(NOW + timedelta(minutes=1)).tick(solo=("voci",))
    async with env.sm() as s:
        assert (await s.get(VoceNotizia, nid)).non_confermata is True


def _ff(events):
    return httpx.Response(200, json=events)


FF_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"


async def test_macro_value_checked_in_the_news_and_compared_by_code(env):
    await env.on("dati_macro")
    rel = NOW - timedelta(minutes=30)
    env.web[FF_URL] = _ff([
        {"title": "CPI m/m", "country": "USD", "date": rel.isoformat(), "impact": "High", "forecast": "0.3%",
         "previous": "0.2%"},
        {"title": "Retail Sales m/m", "country": "USD", "date": rel.isoformat(), "impact": "High",
         "forecast": "0.5%", "previous": "0.1%"},
        {"title": "CPI m/m", "country": "GBP", "date": rel.isoformat(), "impact": "High", "forecast": "0.1%",
         "previous": "0.1%"}])
    await _news(env.sm, "Ahead of CPI: economists expect 0.3%", at=rel - timedelta(hours=2))
    cpi = await _news(env.sm, "US consumer prices rose 0.4% in November, above forecasts", at=rel + timedelta(minutes=2))
    await _news(env.sm, "Retail sales preview", at=rel - timedelta(hours=1))
    env.replies["macro"].append(json.dumps({"dato_testo": "0.4%", "dato": "0.4%", "pressione_tassi": "rialzo",
                                            "lettura": "Inflazione sopra le attese: tassi alti più a lungo."}))
    out = await env.job().tick(solo=("dati_macro",))
    assert out["dati_macro"]["eventi"] == 2 and out["dati_macro"]["trovati"] == 1
    assert len(env.llm) == 1  # retail sales: no news after the release, no question
    user = env.llm[0]["messages"][-1]["content"]
    assert "0.4% in November" in user and "Ahead of CPI" not in user
    async with env.sm() as s:
        rows = {r.evento: r for r in await s.scalars(select(EsitoMacro))}
        esiti = await servizio.esiti_macro(s, [r.chiave for r in rows.values()])
    cpi_row = rows["CPI m/m"]
    assert (cpi_row.esito, cpi_row.uscito, cpi_row.rispetto_attese, cpi_row.news_id) == ("ok", "0.4%", "sopra", cpi)
    assert rows["Retail Sales m/m"].esito == "in_attesa"
    assert esiti[cpi_row.chiave]["rispetto_attese"] == "sopra" and esiti[cpi_row.chiave]["uscito"] == "0.4%"
    assert esiti[rows["Retail Sales m/m"].chiave] == {"uscito": None, "nota": "in lettura"}


async def test_macro_invented_value_is_not_kept_and_the_event_ends_not_found(env):
    await env.on("dati_macro")
    rel = NOW - timedelta(hours=2, minutes=58)
    env.web[FF_URL] = _ff([{"title": "Non-Farm Employment Change", "country": "USD", "date": rel.isoformat(),
                            "impact": "High", "forecast": "215K", "previous": "-6K"}])
    await _news(env.sm, "Nonfarm payrolls beat expectations", at=rel + timedelta(minutes=3))
    env.replies["macro"].append(json.dumps({"dato_testo": "275,000", "dato": "275K", "pressione_tassi": "rialzo",
                                            "lettura": "x"}))
    await env.job().tick(solo=("dati_macro",))
    async with env.sm() as s:
        row = await s.scalar(select(EsitoMacro))
    assert row.esito == "non_trovato" and row.uscito is None and "non trovato" in row.errore


async def test_macro_us_value_from_fred_by_code_without_the_model(env, monkeypatch):
    """A US release FRED publishes: the value, the comparison and the rate pressure come from the code (no model,
    no news); a series FRED has not updated yet waits, then the news path; without the key, the news path."""
    monkeypatch.setenv("SMT_FRED_API_KEY", "test-key")
    get_settings.cache_clear()
    await env.on("dati_macro")
    rel = NOW - timedelta(minutes=40)
    env.web[FF_URL] = _ff([
        {"title": "Retail Sales m/m", "country": "USD", "date": rel.isoformat(), "impact": "High",
         "forecast": "0.0%", "previous": "0.2%"},
        {"title": "Unemployment Claims", "country": "USD", "date": rel.isoformat(), "impact": "High",
         "forecast": "220K", "previous": "193K"}])
    fresh = (rel + timedelta(minutes=9)).astimezone(timezone(timedelta(hours=-6))).strftime("%Y-%m-%d %H:%M:%S-06")
    stale = (rel - timedelta(days=6)).astimezone(timezone(timedelta(hours=-6))).strftime("%Y-%m-%d %H:%M:%S-06")

    def fred_handler(req):
        sid, units = req.url.params["series_id"], req.url.params.get("units")
        assert req.url.params["api_key"] == "test-key"
        if req.url.path.endswith("/fred/series"):
            return httpx.Response(200, json={"seriess": [{"id": sid, "last_updated":
                                                          fresh if sid == "RSAFS" else stale}]})
        assert (sid, units) in (("RSAFS", "pch"), ("ICSA", "lin")), (sid, units)
        return httpx.Response(200, json={"observations": [{"date": "2026-11-01", "value": "0.41237"}]})

    env.web_fn["api.stlouisfed.org"] = fred_handler
    out = await env.job().tick(solo=("dati_macro",))
    assert out["dati_macro"]["trovati"] == 1 and env.llm == []
    async with env.sm() as s:
        rows = {r.evento: r for r in await s.scalars(select(EsitoMacro))}
        esiti = await servizio.esiti_macro(s, [r.chiave for r in rows.values()])
    r = rows["Retail Sales m/m"]
    assert (r.esito, r.uscito, r.rispetto_attese, r.pressione_tassi, r.modello) == ("ok", "0.4%", "sopra",
                                                                                     "rialzo", None)
    assert r.versione == "fred:RSAFS" and "0.0%" in r.lettura
    assert esiti[r.chiave]["fonte"] == "FRED (serie RSAFS), calcolato dal codice"
    assert rows["Unemployment Claims"].esito == "in_attesa"  # FRED not updated yet, no news: waits


FED_FEED = "https://www.federalreserve.gov/feeds/press_monetary.xml"
ECB_FEED = "https://www.ecb.europa.eu/rss/press.html"


def _rss(items):
    body = "".join(f"<item><title>{t}</title><link>{lk}</link><pubDate>{d}</pubDate></item>" for t, lk, d in items)
    return httpx.Response(200, content=f'<?xml version="1.0"?><rss version="2.0"><channel><title>x</title>{body}'
                                       f"</channel></rss>".encode())


async def test_central_banks_read_with_the_previous_document(env):
    await env.on("banche_centrali")
    fed1 = "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261209a.htm"
    fed2 = "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261215a.htm"
    env.web[FED_FEED] = _rss([("Federal Reserve issues FOMC statement", fed2, "Tue, 15 Dec 2026 19:00:00 GMT"),
                              ("Federal Reserve issues FOMC statement", fed1, "Wed, 09 Dec 2026 19:00:00 GMT")])
    env.web[ECB_FEED] = _rss([
        ("ECB selects design for new euro banknotes",
         "https://www.ecb.europa.eu//press/pr/date/2026/html/ecb.pr261214~b5.en.html", "Mon, 14 Dec 2026 17:40:00 +0100"),
        ("Lane: Interview with Le Monde", "https://www.ecb.europa.eu//press/inter/date/2026/html/ecb.in261208~e1.en.html",
         "Tue, 15 Dec 2026 08:30:00 +0100")])
    env.web["https://www.ecb.europa.eu/robots.txt"] = httpx.Response(
        200, text="User-agent: *\nDisallow: /press/inter/\n")
    env.web[fed2] = httpx.Response(200, text="<html><body><h1>FOMC</h1><p>The Committee decided to maintain "
                                             "the target range.</p></body></html>")
    env.replies["banche"].append(json.dumps({"tono": "falco", "decisione": "invariati",
                                             "cosa_cambia": "Tassi fermi, nessun taglio vicino.", "novita": ""}))
    out = await env.job().tick(solo=("banche_centrali",))
    assert out["banche_centrali"]["nuovi"] == 2  # fed1 is older than BANCHE_GIORNI; banknotes skipped
    assert out["banche_centrali"]["letti"] == 1
    assert len(env.llm) == 1 and "maintain the target range" in env.llm[0]["messages"][-1]["content"]
    assert "nessun documento precedente" in env.llm[0]["messages"][-1]["content"]
    assert not any("/press/inter/" in str(r.url) for r in env.calls if "robots" not in str(r.url))
    async with env.sm() as s:
        rows = {r.link: r for r in await s.scalars(select(NotaBanca))}
        dto = await servizio.note_banche(s, days=7, banca=None, now=NOW)
    assert rows[fed2].tono == "falco" and rows[fed2].decisione == "invariati"
    ecb = next(r for r in rows.values() if r.banca == "bce")
    assert ecb.esito is None and ecb.tentativi == 1  # robots.txt forbids it: tried again, then given up
    assert [d["link"] for d in dto["documenti"]] == [fed2]
    # a later Fed document carries the previous one
    fed3 = "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261216a.htm"
    env.web[FED_FEED] = _rss([("Minutes of the FOMC", fed3, "Wed, 16 Dec 2026 13:00:00 GMT")])
    env.web[fed3] = httpx.Response(200, text="<p>Minutes text.</p>")
    env.replies["banche"].append(json.dumps({"tono": "neutro", "decisione": None, "cosa_cambia": "Nulla.",
                                             "novita": "Tono più morbido."}))
    await env.job(NOW + timedelta(minutes=16)).tick(solo=("banche_centrali",))
    assert "Tassi fermi, nessun taglio vicino." in env.llm[-1]["messages"][-1]["content"]


TICKERS = "https://www.sec.gov/files/company_tickers.json"
SUBS = "https://data.sec.gov/submissions/CIK0000320193.json"


async def test_insider_form4_read_by_code_once_without_model_or_master(env):
    await env.on("internal_dealing", model=None)
    async with env.sm() as s:
        await settings.save_switches(s, {settings.MASTER: False})
        await s.commit()
    env.web[TICKERS] = httpx.Response(200, json={"0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."}})
    env.web[SUBS] = httpx.Response(200, json=_submissions([
        ("4", "2026-12-10", "0001140361-26-047716", "xslF345X06/form4.xml"),
        ("10-Q", "2026-11-01", "0000320193-26-000100", "aapl-20260927.htm"),
        ("4", "2026-01-10", "0001140361-26-000001", "xslF345X06/form4.xml")]))
    env.web[f"{ARCH}/000114036126047716/form4.xml"] = httpx.Response(
        200, content=(FIX / "form4_aapl.xml").read_bytes())
    out = await env.job().tick(solo=("internal_dealing",))
    assert out["internal_dealing"]["documenti"] == 1 and out["internal_dealing"]["operazioni"] == 1
    async with env.sm() as s:
        rows = list(await s.scalars(select(OperazioneInsider)))
        dto = await servizio.operazioni_insider(s, "aapl", days=30, now=NOW)
    assert len(rows) == 1 and rows[0].codice == "S" and rows[0].piano_10b5_1
    assert dto["riepilogo"]["vendite_piano_10b5_1"]["operazioni"] == 1
    assert dto["operazioni"][0]["persona"] == "Newstead Jennifer"
    n = len([c for c in env.calls if c.url.path.endswith("form4.xml")])
    await env.job(NOW + timedelta(minutes=31)).tick(solo=("internal_dealing",))
    assert len([c for c in env.calls if c.url.path.endswith("form4.xml")]) == n  # read once
    assert not env.llm


async def test_links_from_the_annual_report_once_names_checked(env):
    await env.on("legami")
    env.web[TICKERS] = httpx.Response(200, json={
        "0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."},
        "1": {"cik_str": 1046179, "ticker": "TSM", "title": "TAIWAN SEMICONDUCTOR MANUFACTURING CO LTD"}})
    env.web[SUBS] = httpx.Response(200, json=_submissions([
        ("10-K", "2026-10-31", "0000320193-26-000090", "aapl-20260927.htm")]))
    env.web[f"{ARCH}/000032019326000090/aapl-20260927.htm"] = httpx.Response(200, text=(
        "<p>Item 1. Business.</p><p>Nothing here.</p>"
        "<p>We rely on Taiwan Semiconductor Manufacturing Company for substantially all of our chips.</p>"
        "<p>We compete with Samsung Electronics in smartphones.</p>"))
    env.replies["legami"].append(json.dumps({
        "fornitori": ["Taiwan Semiconductor Manufacturing Company", "Foxconn"], "clienti": [],
        "concorrenti": ["Samsung Electronics"]}))
    out = await env.job().tick(solo=("legami",))
    assert out["legami"]["letti"] == 1 and out["legami"]["nomi"] == 2  # Foxconn is not in the text
    assert "Nothing here" not in env.llm[0]["messages"][-1]["content"]
    await env.job(NOW + timedelta(hours=2)).tick(solo=("legami",))
    assert len(env.llm) == 1  # the same report is not read again
    await _news(env.sm, "TSMC faces export probe", at=NOW - timedelta(hours=3), grave=True, simbolo="TSM",
                titoli=[{"simbolo": "TSM", "ruolo": "principale", "direzione": "negativa"}])
    async with env.sm() as s:
        rows = {r.nome: r for r in await s.scalars(select(Legame))}
        lettura = await s.get(LetturaLegami, "AAPL")
        dto = await servizio.legami_di(s, "AAPL", NOW)
        tutti = await servizio.legami_di(s, None, NOW)
    assert rows["Taiwan Semiconductor Manufacturing Company"].legato == "TSM"
    assert rows["Samsung Electronics"].legato is None and lettura.esito == "ok" and lettura.nomi == 2
    assert dto["dal_bilancio"]["fornitori"] == [{"nome": "Taiwan Semiconductor Manufacturing Company",
                                                 "ticker": "TSM"}]
    gravi = dto["notizie_gravi_legati"]
    assert len(gravi) == 1 and gravi[0]["legato"] == "TSM" and gravi[0]["relazione"] == "fornitore"
    assert tutti["notizie_gravi_legati"][0]["simbolo"] == "AAPL"


# --- review 16/12 ----------------------------------------------------------------------------------------------------
async def test_heavy_text_work_runs_off_the_event_loop(env, monkeypatch):
    """The 10-K to text, its passages and the rumour filter run in a thread: the worker's loop also serves the
    synthetic stops of real positions."""
    import threading

    from smtrading.informazioni import legami as legami_mod
    from smtrading.informazioni import voci as voci_mod

    seen: dict[str, list[bool]] = {"html": [], "passaggi": [], "sospetta": []}

    def spy(name, fn):
        def wrapped(*a, **k):
            seen[name].append(threading.current_thread() is threading.main_thread())
            return fn(*a, **k)
        return wrapped

    monkeypatch.setattr(info_job, "html_to_text", spy("html", info_job.html_to_text))
    monkeypatch.setattr(legami_mod, "passaggi", spy("passaggi", legami_mod.passaggi))
    monkeypatch.setattr(voci_mod, "sospetta", spy("sospetta", voci_mod.sospetta))
    await env.on("voci", "legami")
    await _news(env.sm, "Halvern in talks to buy Corvane, people familiar with the matter said",
                at=NOW - timedelta(hours=1))
    env.replies["voci"].append('{"non_confermata": true, "motivo": "fonti anonime"}')
    env.web[TICKERS] = httpx.Response(200, json={"0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."}})
    env.web[SUBS] = httpx.Response(200, json=_submissions([
        ("10-K", "2026-10-31", "0000320193-26-000090", "aapl-20260927.htm")]))
    env.web[f"{ARCH}/000032019326000090/aapl-20260927.htm"] = httpx.Response(
        200, text="<p>We compete with Samsung Electronics in smartphones.</p>")
    env.replies["legami"].append(json.dumps({"fornitori": [], "clienti": [], "concorrenti": ["Samsung Electronics"]}))
    out = await env.job().tick(solo=("voci", "legami"))
    assert out["voci"]["lette"] == 1 and out["legami"]["letti"] == 1
    assert all(seen.values()) and not any(any(v) for v in seen.values()), seen


async def test_invalid_rumour_answer_is_tried_once_more_the_next_day(env):
    await env.on("voci")
    nid = await _news(env.sm, "Exclusive: Rivian weighs sale, sources say", at=NOW - timedelta(hours=1))
    env.replies["voci"].append("not json")
    await env.job().tick(solo=("voci",))
    async with env.sm() as s:
        row = await s.get(VoceNotizia, nid)
        assert (row.esito, row.tentativi) == ("errore", 1)
    await env.job(NOW + timedelta(hours=2)).tick(solo=("voci",))
    assert len(env.llm) == 1  # not the same day
    env.replies["voci"].append("still not json")
    out = await env.job(NOW + timedelta(days=1, minutes=1)).tick(solo=("voci",))
    assert len(env.llm) == 2 and out["voci"]["riprovate"] == 1
    async with env.sm() as s:
        row = await s.get(VoceNotizia, nid)
        assert (row.esito, row.tentativi) == ("errore", 2)
    await env.job(NOW + timedelta(days=2, minutes=2)).tick(solo=("voci",))
    assert len(env.llm) == 2  # once more only: never a loop
    # a retry that succeeds
    nid2 = await _news(env.sm, "Rumour: Corvane reportedly near a deal", at=NOW + timedelta(days=2))
    env.replies["voci"].append("{}")
    await env.job(NOW + timedelta(days=2, hours=1)).tick(solo=("voci",))
    env.replies["voci"].append('{"non_confermata": true, "motivo": "voce"}')
    await env.job(NOW + timedelta(days=3, hours=1, minutes=1)).tick(solo=("voci",))
    async with env.sm() as s:
        row = await s.get(VoceNotizia, nid2)
        assert (row.esito, row.tentativi, row.non_confermata, row.errore) == ("ok", 2, True, None)


async def test_invalid_annual_report_answer_is_tried_once_more_the_next_day(env):
    await env.on("legami")
    env.web[TICKERS] = httpx.Response(200, json={"0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."}})
    env.web[SUBS] = httpx.Response(200, json=_submissions([
        ("10-K", "2026-10-31", "0000320193-26-000090", "aapl-20260927.htm")]))
    env.web[f"{ARCH}/000032019326000090/aapl-20260927.htm"] = httpx.Response(
        200, text="<p>We compete with Samsung Electronics in smartphones.</p>")
    env.replies["legami"].append("not json")
    await env.job().tick(solo=("legami",))
    async with env.sm() as s:
        lettura = await s.get(LetturaLegami, "AAPL")
        assert (lettura.esito, lettura.tentativi) == ("errore", 1)
    await env.job(NOW + timedelta(hours=2)).tick(solo=("legami",))
    assert len(env.llm) == 1  # not the same day
    env.replies["legami"].append(json.dumps({"fornitori": [], "clienti": [], "concorrenti": ["Samsung Electronics"]}))
    out = await env.job(NOW + timedelta(days=1, minutes=1)).tick(solo=("legami",))
    assert len(env.llm) == 2 and out["legami"]["letti"] == 1
    async with env.sm() as s:
        lettura = await s.get(LetturaLegami, "AAPL")
        assert (lettura.esito, lettura.tentativi, lettura.nomi) == ("ok", 2, 1)
    await env.job(NOW + timedelta(days=2, minutes=2)).tick(solo=("legami",))
    assert len(env.llm) == 2


async def test_annual_report_tried_twice_then_left(env):
    await env.on("legami")
    env.web[TICKERS] = httpx.Response(200, json={"0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."}})
    env.web[SUBS] = httpx.Response(200, json=_submissions([
        ("10-K", "2026-10-31", "0000320193-26-000090", "aapl-20260927.htm")]))
    env.web[f"{ARCH}/000032019326000090/aapl-20260927.htm"] = httpx.Response(
        200, text="<p>We compete with Samsung Electronics in smartphones.</p>")
    env.replies["legami"] += ["bad", "bad again"]
    await env.job().tick(solo=("legami",))
    await env.job(NOW + timedelta(days=1, minutes=1)).tick(solo=("legami",))
    await env.job(NOW + timedelta(days=2, minutes=2)).tick(solo=("legami",))
    assert len(env.llm) == 2
    async with env.sm() as s:
        lettura = await s.get(LetturaLegami, "AAPL")
        assert (lettura.esito, lettura.tentativi) == ("errore", 2)
