"""Fonti europee (uso 5): the collection into `news_items`, the local model's translation and symbol linking, the
worker job's switches, the admin API and the agents' read-only tool `get_news_europa`. Feeds and model are fake
(`httpx.MockTransport`); Postgres and Redis are the test containers."""

# ruff: noqa: F811  (the `env` fixture of test_admin_users, imported then requested)

import json
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path

import httpx
import pytest
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker
from test_admin_users import env as admin_env  # noqa: F401

from smtrading.agents.models import McpAuditLog
from smtrading.agents.service import create_agent
from smtrading.brokers.models import BrokerLink
from smtrading.common.db import make_engine
from smtrading.connectors.models import Connector
from smtrading.datasources import gateway
from smtrading.engine.models import Order, OrderSide, OrderStatus, OrderType
from smtrading.fontieu import job as fjob
from smtrading.fontieu import raccolta, simboli, traduzione
from smtrading.fontieu import settings as fs
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.newsllm import settings as llm_settings
from smtrading.portfolios.models import Portfolio
from smtrading.positions.models import Position
from smtrading.storico.dati_models import NewsRow
from smtrading.watch.models import Watchlist, WatchlistItem

NOW = datetime.now(UTC).replace(microsecond=0)


def rss(*items: tuple[str, str, datetime, str | None]) -> bytes:
    body = "".join(
        f"<item><title>{t}</title><link>{link}</link><pubDate>{ts.strftime('%a, %d %b %Y %H:%M:%S +0000')}</pubDate>"
        + (f"<description>{d}</description>" if d else "") + "</item>" for t, link, ts, d in items)
    return f'<?xml version="1.0"?><rss version="2.0"><channel><title>x</title>{body}</channel></rss>'.encode()


ECB = rss(("ECB keeps interest rates unchanged", "https://www.ecb.europa.eu/press/pr/1.en.html", NOW - timedelta(hours=2),
           "The Governing Council decided to keep rates unchanged."),
          ("Enel and the ECB: a speech on energy prices", "https://www.ecb.europa.eu/press/key/2.en.html",
           NOW - timedelta(hours=1), "Enel was mentioned in the speech."))


def answer(titolo="La BCE lascia i tassi invariati", sommario="Il Consiglio direttivo ha deciso.", simboli_=()):
    return json.dumps({"titolo_it": titolo, "sommario_it": sommario, "simboli": list(simboli_)})


@pytest.fixture
async def env(fresh_db, redis_url, monkeypatch):
    for k, v in (("DATABASE_URL", fresh_db), ("REDIS_URL", redis_url), ("MASTER_KEY", "test-master-key"),
                 ("ADMIN_EMAIL", "admin@example.com"), ("ADMIN_PASSWORD", "test-password")):
        monkeypatch.setenv(f"SMT_{k}", v)
    engine = make_engine(fresh_db)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    redis = Redis.from_url(redis_url)
    await redis.flushdb()

    class Env:
        pass

    e = Env()
    e.sm, e.redis = sm, redis
    e.feed_calls, e.robots_calls, e.llm_calls, e.replies = [], [], [], []
    e.feeds = {"https://www.ecb.europa.eu/rss/press.html": ECB}
    e.robots: dict[str, httpx.Response] = {}  # host -> its robots.txt (none: 404, no robots.txt)
    e.llm_down = False

    def feeds(req: httpx.Request) -> httpx.Response:
        assert req.headers["user-agent"] == "lettore-feed/1.0"
        if req.url.path == "/robots.txt":
            e.robots_calls.append(str(req.url))
            return e.robots.get(req.url.host) or httpx.Response(404)
        e.feed_calls.append(str(req.url))
        body = e.feeds.get(str(req.url))
        return httpx.Response(200, content=body) if body is not None else httpx.Response(404)

    def llm(req: httpx.Request) -> httpx.Response:
        if e.llm_down:
            raise httpx.ConnectError("refused")
        if req.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "qwen3-14b"}]})
        e.llm_calls.append(json.loads(req.content))
        r = e.replies.pop(0) if e.replies else answer()
        return httpx.Response(200, json={"choices": [{"message": {"content": r}}]})

    e.http = lambda: httpx.AsyncClient(transport=httpx.MockTransport(feeds))
    monkeypatch.setattr(fjob, "client_factory", e.http)
    monkeypatch.setattr(gateway, "client_factory", lambda: httpx.AsyncClient(transport=httpx.MockTransport(llm)))
    async with sm() as s:
        for sym, name, cls in (("ENEL.MI", "Enel S.p.A.", AssetClass.eu_equity),
                               ("SAP.DE", "SAP SE", AssetClass.eu_equity),
                               ("ISP.MI", "Intesa Sanpaolo S.p.A.", AssetClass.eu_equity),
                               ("TSLA", "Tesla, Inc.", AssetClass.us_equity)):
            s.add(Instrument(symbol=sym, name=name, asset_class=cls, market="MTA", currency="EUR"))
        await s.flush()
        link = BrokerLink(name=f"L-{uuid.uuid4().hex[:8]}", kind="etoro_live")
        s.add(link)
        await s.flush()
        p = Portfolio(name="Portafoglio Reale Europa", code="RIT", broker_link_id=link.id)
        s.add(p)
        await s.flush()
        s.add(Position(portfolio_id=p.id, symbol="ENEL.MI", qty=D(10), avg_price=D(7)))
        s.add(Position(portfolio_id=p.id, symbol="TSLA", qty=D(1), avg_price=D(400)))  # not European
        s.add(Order(portfolio_id=p.id, symbol="ISP.MI", side=OrderSide.buy, type=OrderType.limit, qty=D(1),
                    limit_price=D(4), status=OrderStatus.filled, role="entry"))
        agent, _ = await create_agent(s, "News Analyst")
        wl = Watchlist(agent_id=agent.id, name="europa")
        s.add(wl)
        await s.flush()
        s.add(WatchlistItem(watchlist_id=wl.id, symbol="SAP.DE"))
        await s.commit()
    yield e
    await redis.flushdb()
    await redis.aclose()
    await engine.dispose()


async def news(sm) -> list[NewsRow]:
    async with sm() as s:
        return list((await s.scalars(select(NewsRow).order_by(NewsRow.published_at))).all())


async def switch_on(sm, *, sources=("bce_comunicati",), model: str | None = "qwen3-14b", master=True):
    async with sm() as s:
        await fs.save_switches(s, master=True, per_source={c: True for c in sources})
        if model:
            await llm_settings.save_models(s, {"fonti_eu": model})
        (await s.get(Connector, "local_llm")).enabled = master
        await s.commit()


async def test_titles_of_interest_held_traded_watched_european_only(env):
    async with env.sm() as s:
        got = await simboli.interesse(s, NOW)
    assert got == {"ENEL.MI": "Enel S.p.A.", "ISP.MI": "Intesa Sanpaolo S.p.A.", "SAP.DE": "SAP SE"}
    assert next(iter(got)) == "ENEL.MI"  # held first


async def test_defaults_everything_off_and_no_model(env):
    async with env.sm() as s:
        sw = await fs.load_switches(s)
        assert sw == {"fonti_eu": False, "fonti": {"bce_comunicati": False, "cnmv_ip": False, "cnmv_oir": False,
                                                   "teleborsa": False, "istat": False}}
        assert await fs.model(s) is None
        assert await fs.active_sources(s) == []
        with pytest.raises(ValueError):
            await fs.save_switches(s, per_source={"sole24ore": True})
        assert await llm_settings.job_model(s, "fonti_eu") is None  # never another job's model


async def test_collection_writes_news_items_once_with_language_symbols_and_no_summary(env):
    async with env.http() as http:
        out = await raccolta.raccogli(env.sm, env.redis, http, [fs.fonti.FONTI_BASE[0]], NOW)
    assert out == {"bce_comunicati": {"voci": 2, "nuove": 2, "errore": None}}
    rows = await news(env.sm)
    assert [(r.provider, r.source, r.language, r.country, r.symbols) for r in rows] == [
        ("fonti_eu", "BCE — comunicati, discorsi e interviste", "en", "EU", []),
        ("fonti_eu", "BCE — comunicati, discorsi e interviste", "en", "EU", ["ENEL.MI"])]
    # the summary waits in Redis for the translation, never in Postgres
    assert (await env.redis.get(f"fontieu:sommario:{rows[1].id}")).decode() == "Enel was mentioned in the speech."
    assert 0 < await env.redis.ttl(f"fontieu:sommario:{rows[1].id}") <= raccolta.SUMMARY_TTL_S
    async with env.http() as http:
        out = await raccolta.raccogli(env.sm, env.redis, http, [fs.fonti.FONTI_BASE[0]], NOW)
    assert out["bce_comunicati"]["nuove"] == 0 and len(await news(env.sm)) == 2


async def test_a_stored_switch_of_a_removed_source_is_ignored(env):
    # ANSA was in the registry until Matteo excluded it (11/12): a switch stored for it reads nothing, and goes away
    async with env.sm() as s:
        await llm_settings._put(s, fs.SWITCHES_KEY, {"fonti_eu": True, "fonti": {"ansa_economia": True,
                                                                                 "bce_comunicati": True}})
        await s.commit()
    async with env.sm() as s:
        sw = await fs.load_switches(s)
        assert sw["fonti"] == {"bce_comunicati": True, "cnmv_ip": False, "cnmv_oir": False, "teleborsa": False,
                               "istat": False}
        assert [f.codice for f in await fs.active_sources(s)] == ["bce_comunicati"]
        with pytest.raises(ValueError):
            await fs.save_switches(s, per_source={"ansa_economia": True})
        await fs.save_switches(s, per_source={"cnmv_ip": True})
        assert "ansa_economia" not in (await llm_settings._get(s, fs.SWITCHES_KEY))["fonti"]


async def test_collection_failure_of_one_source_is_told_and_others_go_on(env):
    company = fs.fonti.fonte_ir({"codice": "enel", "nome": "Enel comunicati", "url": "https://enel.example/rss",
                                 "lingua": "it", "paese": "IT", "simbolo": "ENEL.MI"})
    env.feeds["https://enel.example/rss"] = rss(("Risultati dei nove mesi", "https://enel.example/c/1",
                                                  NOW - timedelta(hours=3), None))
    gone = fs.fonti.fonte_ir({"codice": "sparito", "nome": "Feed sparito", "url": "https://gone.example/rss",
                              "lingua": "it"})
    async with env.http() as http:
        out = await raccolta.raccogli(env.sm, env.redis, http, [gone, company], NOW)  # gone: 404 here
    assert out["ir:sparito"]["errore"] == "HTTP 404" and out["ir:enel"]["nuove"] == 1
    (row,) = await news(env.sm)
    assert row.symbols == ["ENEL.MI"] and row.language == "it"  # the company feed's own symbol


async def test_collection_respects_robots_txt_of_every_feed(env):
    company = fs.fonti.fonte_ir({"codice": "enel", "nome": "Enel comunicati", "url": "https://enel.example/ir/rss",
                                 "lingua": "it", "paese": "IT", "simbolo": "ENEL.MI"})
    other = fs.fonti.fonte_ir({"codice": "eni", "nome": "Eni comunicati", "url": "https://eni.example/rss",
                               "lingua": "it", "paese": "IT", "simbolo": "ENI.MI"})
    env.feeds["https://enel.example/ir/rss"] = rss(("Risultati", "https://enel.example/c/1", NOW, None))
    env.feeds["https://eni.example/rss"] = rss(("Risultati Eni", "https://eni.example/c/1", NOW, None))
    env.robots["www.ecb.europa.eu"] = httpx.Response(200, text="User-agent: *\nDisallow: /rss/\n")
    env.robots["enel.example"] = httpx.Response(200, text="User-agent: *\nDisallow: /private/\n")
    env.robots["eni.example"] = httpx.Response(503)
    async with env.http() as http:
        out = await raccolta.raccogli(env.sm, env.redis, http, [fs.fonti.FONTI_BASE[0], company, other], NOW)
    assert out["bce_comunicati"] == {"voci": 0, "nuove": 0, "errore": "robots.txt non permette la lettura"}
    assert out["ir:eni"] == {"voci": 0, "nuove": 0, "errore": "robots.txt non leggibile: feed non letto",
                             "guasto": "server"}
    assert out["ir:enel"]["nuove"] == 1 and out["ir:enel"]["errore"] is None
    assert env.feed_calls == ["https://enel.example/ir/rss"]  # the disallowed feeds are never asked
    assert sorted(env.robots_calls) == ["https://enel.example/robots.txt", "https://eni.example/robots.txt",
                                        "https://www.ecb.europa.eu/robots.txt"]


async def test_cnmv_items_headline_issuer_and_subject_linked_by_name(env):
    async with env.sm() as s:
        s.add(Instrument(symbol="UNI.MC", name="Unicaja Banco, S.A.", asset_class=AssetClass.eu_equity,
                         market="BME", currency="EUR"))
        wl = (await s.scalars(select(Watchlist))).one()
        s.add(WatchlistItem(watchlist_id=wl.id, symbol="UNI.MC"))
        await s.commit()
    cnmv = next(f for f in fs.fonti.FONTI_BASE if f.codice == "cnmv_oir")
    sample = (Path(__file__).parents[1] / "fixtures" / "fontieu" / "rss_cnmv_oir.xml").read_bytes()
    # a second filing of the same issuer on the same day is its own story
    env.feeds[cnmv.url] = sample.replace(b"    </item>\n  </Channel>", b"""    </item>
    <item>
      <Title>UNICAJA BANCO, S.A.</Title>
      <link><![CDATA[https://www.cnmv.es/Portal/Otra-Informacion-Relevante/Resultado-OIR.aspx?nreg=44029]]></link>
      <pubDate>Fri, 11 Dec 2026 12:10:00 GMT</pubDate>
      <description><![CDATA[<p><b>13:10  11/12/2026  </b> Otra informaci\xc3\xb3n relevante<BR/><BR/>Calendario de dividendos</p>]]></description>
    </item>
  </Channel>""")
    async with env.http() as http:
        out = await raccolta.raccogli(env.sm, env.redis, http, [cnmv], NOW)
    assert out["cnmv_oir"] == {"voci": 4, "nuove": 4, "errore": None}
    rows = {r.title: r for r in await news(env.sm)}
    assert set(rows) == {
        "ENCE ENERGIA Y CELULOSA, S.A.: Otra información relevante — Sentencia Tribunal Constitucional",
        "UNICAJA BANCO, S.A.: Otra información relevante — La sociedad informa del requerimiento MREL",
        "UNICAJA BANCO, S.A.: Otra información relevante — Calendario de dividendos",
        ("BNP PARIBAS ISSUANCE, B.V.: Sobre instrumentos financieros — BNPP Notificación -- Turbos --> Barreras "
        "alcanzadas durante la sesión del 11/12/2026")}
    assert rows["UNICAJA BANCO, S.A.: Otra información relevante — Calendario de dividendos"].symbols == ["UNI.MC"]
    assert rows["ENCE ENERGIA Y CELULOSA, S.A.: Otra información relevante — Sentencia Tribunal Constitucional"]\
        .symbols == []
    assert {(r.language, r.country, r.source) for r in rows.values()} == {
        ("es", "ES", "CNMV — altre informazioni rilevanti (emittenti spagnoli)")}


async def test_translation_without_model_does_nothing(env):
    await switch_on(env.sm, model=None)
    async with env.http() as http:
        await raccolta.raccogli(env.sm, env.redis, http, [fs.fonti.FONTI_BASE[0]], NOW)
    res = await traduzione.traduci(env.sm, env.redis, now=NOW, limit=10)
    assert res.error == "modello non scelto" and res.tradotte == 0 and env.llm_calls == []


async def test_translation_keeps_the_reading_and_adds_only_verified_symbols(env):
    await switch_on(env.sm)
    async with env.http() as http:
        await raccolta.raccogli(env.sm, env.redis, http, [fs.fonti.FONTI_BASE[0]], NOW)
    env.replies[:] = [answer("Enel e la BCE: un discorso sui prezzi dell'energia", "Enel citata.",
                             ["ENEL.MI", "ISP.MI", "TSLA"]),  # newest first; ISP not cited, TSLA not in the list
                      "non json"]
    res = await traduzione.traduci(env.sm, env.redis, now=NOW, limit=10)
    assert (res.tradotte, res.errori, res.error) == (1, 1, None)
    assert [c["model"] for c in env.llm_calls] == ["qwen3-14b", "qwen3-14b"]
    first = env.llm_calls[0]["messages"][-1]["content"]
    assert "Enel was mentioned in the speech." in first and "ENEL.MI — Enel S.p.A." in first and "TSLA" not in first
    rows = await news(env.sm)
    got = await traduzione.letture(env.redis, [r.id for r in rows])
    assert got[rows[1].id]["esito"] == "ok" and got[rows[1].id]["simboli"] == ["ENEL.MI"]
    assert got[rows[1].id]["titolo_it"].startswith("Enel e la BCE")
    assert got[rows[0].id]["esito"] == "errore"
    assert rows[1].symbols == ["ENEL.MI"]
    # nothing is asked again
    res = await traduzione.traduci(env.sm, env.redis, now=NOW, limit=10)
    assert res.tradotte == 0 and len(env.llm_calls) == 2


async def test_translation_adds_a_symbol_the_feed_did_not_tag(env):
    env.feeds["https://www.ecb.europa.eu/rss/press.html"] = rss(
        ("Intesa Sanpaolo: ECB approves buyback", "https://www.ecb.europa.eu/press/x.en.html", NOW, None))
    await switch_on(env.sm)
    async with env.http() as http:
        await raccolta.raccogli(env.sm, env.redis, http, [fs.fonti.FONTI_BASE[0]], NOW)
    (row,) = await news(env.sm)
    assert row.symbols == ["ISP.MI"]  # linked at collection already
    env.replies[:] = [answer("Intesa Sanpaolo: la BCE approva il riacquisto", None, ["ISP.MI", "ENEL.MI"])]
    await traduzione.traduci(env.sm, env.redis, now=NOW, limit=10)
    (row,) = await news(env.sm)
    assert row.symbols == ["ISP.MI"]


async def test_unreachable_model_stops_the_batch(env):
    await switch_on(env.sm)
    async with env.http() as http:
        await raccolta.raccogli(env.sm, env.redis, http, [fs.fonti.FONTI_BASE[0]], NOW)
    env.llm_down = True
    res = await traduzione.traduci(env.sm, env.redis, now=NOW, limit=10)
    assert res.unreachable and res.tradotte == 0
    rows = await news(env.sm)
    assert await traduzione.letture(env.redis, [r.id for r in rows]) == {}  # both still pending


async def test_job_off_does_nothing_on_collects_every_15_minutes(env):
    j = fjob.FontiEuJob(env.sm, env.redis, clock=lambda: NOW)
    assert await j.tick() is None and env.feed_calls == []
    await switch_on(env.sm, sources=(), model=None)
    out = await j.tick()  # on, but no source on: nothing read
    assert out == {"raccolta": 0, "tradotte": 0} and env.feed_calls == []
    async with env.sm() as s:
        await fs.save_switches(s, per_source={"bce_comunicati": True})
        await s.commit()
    j2 = fjob.FontiEuJob(env.sm, env.redis, clock=lambda: NOW + timedelta(minutes=16))
    out = await j2.tick()
    assert out["raccolta"] == 2 and len(env.feed_calls) == 1
    out = await fjob.FontiEuJob(env.sm, env.redis, clock=lambda: NOW + timedelta(minutes=20)).tick()
    assert "raccolta" not in out and len(env.feed_calls) == 1
    async with env.sm() as s:
        st = await fs.load_state(s)
    assert st["traduzione"]["esito"] == "modello non scelto"
    assert st["raccolta"]["fonti"]["bce_comunicati"]["nuove"] == 2


async def test_job_translates_with_the_master_on(env):
    await switch_on(env.sm)
    out = await fjob.FontiEuJob(env.sm, env.redis, clock=lambda: NOW).tick()
    assert out == {"raccolta": 2, "tradotte": 2}
    await switch_on(env.sm, master=False)
    async with env.sm() as s:
        await s.execute(NewsRow.__table__.delete())
        await s.commit()
    out = await fjob.FontiEuJob(env.sm, env.redis, clock=lambda: NOW + timedelta(minutes=30)).tick()
    assert "tradotte" not in out
    async with env.sm() as s:
        assert (await fs.load_state(s))["traduzione"]["esito"] == "modello locale spento"


# --- the agents' tool --------------------------------------------------------------------------------------------


async def test_get_news_europa_with_translation_and_filters(mcp_server, mcp_call, redis_url):
    engine = make_engine(mcp_server.db_url)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    redis = Redis.from_url(redis_url)
    async with sm() as s:
        s.add(Instrument(symbol="ENEL.MI", name="Enel S.p.A.", asset_class=AssetClass.eu_equity, market="MTA",
                         currency="EUR"))
        await s.commit()
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=ECB))) as http:
        await raccolta.raccogli(sm, redis, http, [fs.fonti.FONTI_BASE[0]], NOW)
    rows = await news(sm)
    async with sm() as s:  # the symbol the collection links when ENEL.MI is of interest (see the tests above)
        await s.execute(NewsRow.__table__.update().where(NewsRow.id == rows[1].id).values(symbols=["ENEL.MI"]))
        await s.commit()
    await redis.set(f"fontieu:trad:{rows[1].id}", json.dumps({
        "esito": "ok", "titolo_it": "Enel e la BCE", "sommario_it": None, "simboli_modello": ["ENEL.MI"],
        "simboli": ["ENEL.MI"], "modello": "qwen3-14b", "tradotta_at": NOW.isoformat()}))
    try:
        err, out = await mcp_call(mcp_server.url, mcp_server.token, "get_news_europa", {})
        assert not err, out
        assert out["count"] == 2 and "non un ordine" in out["note"]
        first = out["items"][0]
        assert first["title"].startswith("Enel and the ECB") and first["language"] == "en"
        assert first["traduzione"] == {"titolo_it": "Enel e la BCE", "simboli_modello": ["ENEL.MI"],
                                       "modello": "qwen3-14b", "tradotta_at": NOW.isoformat()}
        assert "traduzione" not in out["items"][1]
        err, out = await mcp_call(mcp_server.url, mcp_server.token, "get_news_europa",
                                  {"symbol": "enel.mi", "source": "bce_comunicati", "language": "EN"})
        assert not err and [i["symbols"] for i in out["items"]] == [["ENEL.MI"]]
        err, out = await mcp_call(mcp_server.url, mcp_server.token, "get_news_europa", {"language": "de"})
        assert not err and out["count"] == 0
        err, out = await mcp_call(mcp_server.url, mcp_server.token, "get_news_europa", {"since": "2026-13-01"})
        assert err
    finally:
        await redis.delete(f"fontieu:trad:{rows[1].id}")
        await redis.aclose()
        await engine.dispose()


# --- the admin API -----------------------------------------------------------------------------------------------


async def test_admin_api_switches_feeds_and_audit(admin_env):
    email, _ = await admin_env.add_user("admin")
    c = await admin_env.client(email)
    r = await c.get("/api/elaborazioni-gpu/fonti-eu")
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["acceso"] is False and b["modello"] is None and b["feed_ir"] == []
    assert [(f["codice"], f["esito_termini"], f["acceso"]) for f in b["fonti"]] == [
        ("bce_comunicati", "consentita", False), ("cnmv_ip", "consentita", False), ("cnmv_oir", "consentita", False),
        ("teleborsa", "dubbia", False), ("istat", "consentita", False)]
    assert b["raccolta"]["ogni_minuti"] == 15
    r = await c.put("/api/elaborazioni-gpu/fonti-eu", json={
        "fonti_eu": True, "fonti": {"bce_comunicati": True},
        "feed_ir": [{"codice": "enel", "nome": "Enel comunicati", "url": "https://enel.example/rss", "lingua": "it",
                     "simbolo": "ENEL.MI", "termini": "letti 11/12"}]})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["acceso"] is True
    assert {f["codice"]: f["acceso"] for f in b["fonti"]} == {
        "bce_comunicati": True, "cnmv_ip": False, "cnmv_oir": False, "teleborsa": False, "istat": False, "ir:enel": False}
    assert b["feed_ir"][0]["codice"] == "enel"
    assert (await c.put("/api/elaborazioni-gpu/fonti-eu", json={})).status_code == 400
    assert (await c.put("/api/elaborazioni-gpu/fonti-eu", json={"fonti": {"x": True}})).status_code == 400
    assert (await c.put("/api/elaborazioni-gpu/fonti-eu", json={"feed_ir": [{"codice": "a", "url": "http://x"}]})
            ).status_code == 400
    async with admin_env.sm() as s:
        audit = (await s.scalars(select(McpAuditLog).where(McpAuditLog.method == "admin:fonti_eu"))).all()
    assert len(audit) == 1 and audit[0].params["fonti_eu"] is True
    viewer, _ = await admin_env.add_user("viewer")
    v = await admin_env.client(viewer)
    assert (await v.get("/api/elaborazioni-gpu/fonti-eu")).status_code == 200
    assert (await v.put("/api/elaborazioni-gpu/fonti-eu", json={"fonti_eu": False})).status_code == 403
