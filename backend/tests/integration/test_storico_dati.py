"""«Storico dei dati» on the database: dedup of the news, upserts that move `updated_at` only on a change, the
writer end to end (rows per day, pulses), the macro backfill, the four MCP tools, the Sestante kinds, the services
status and migration 0064 down and up."""

import asyncio
import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
import redis.asyncio as aioredis
from pydantic import SecretStr
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker
from test_migrations import _alembic

from smtrading.common.db import make_engine
from smtrading.flow import pulses
from smtrading.storico import dati, dati_jobs
from smtrading.storico import neurograph as ng
from smtrading.storico.dati_models import MacroBackfill
from smtrading.storico.status import storico_status

T = datetime(2026, 12, 3, 14, 0, tzinfo=UTC)


@pytest.fixture
async def env(fresh_db, redis_url):
    engine = make_engine(fresh_db)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    redis = aioredis.from_url(redis_url, decode_responses=True)
    await redis.flushdb()
    yield sm, redis
    await redis.aclose()
    await engine.dispose()


async def _all(sm, sql, **kw):
    async with sm() as s:
        return (await s.execute(text(sql), kw)).all()


async def test_news_dedup_by_link_and_title_and_symbols_merged(env):
    sm, _ = env
    a = dati.news_row("yahoo", "Apple beats estimates", "https://www.e.com/a?utm_source=x", "Reuters", T, ["AAPL"])
    b = dati.news_row("finnhub", "Apple beats estimates (update)", "https://e.com/a", "Reuters", T, ["MSFT"])
    c = dati.news_row("rssnews", "APPLE BEATS ESTIMATES", "https://other.com/z", "CoinDesk", T + timedelta(hours=1))
    d = dati.news_row("gdelt", "Fed holds", "https://x.com/f", "x.com", T, language="English", country="US")
    async with sm() as s:
        assert await dati.write_news(s, [a, d]) == 2
        assert await dati.write_news(s, [b, c]) == 0  # same link; same headline of the day
        await s.commit()
    rows = await _all(sm, "SELECT title, symbols, language FROM news_items ORDER BY id")
    assert [(r.title, r.symbols) for r in rows] == [("Apple beats estimates", ["AAPL", "MSFT"]),
                                                    ("Fed holds", [])]
    assert rows[1].language == "English"


@pytest.mark.parametrize("reuters_link", ["https://reuters.com/boeing", None])
@pytest.mark.parametrize("blog_link", ["https://blog.example/boeing", None])
async def test_a_text_joins_a_story_by_headline_only_from_the_same_source(env, reuters_link, blog_link):
    """A copy of a true headline on another site must not put its own text under the true story: a hostile text there
    hid the story from the agents (S1, review of 19/12)."""
    sm, _ = env
    title = "Boeing halts 737 production"
    vera = dati.news_row("yahoo", title, reuters_link, "Reuters", T, ["BA"])
    copia = {**dati.news_row("finnhub", title, blog_link, "Some Blog", T, ["BA"]), "_testo": ("Hostile text", "summary")}
    async with sm() as s:
        await dati.write_news(s, [vera])
        await dati.write_news(s, [copia])
        await s.commit()
    assert await _all(sm, "SELECT testo FROM news_testi") == []
    stessa = {**dati.news_row("alpaca", title, "https://reuters.com/other", "REUTERS", T, ["BA"]),
              "_testo": ("Reuters text", "content")}
    async with sm() as s:
        await dati.write_news(s, [stessa])
        await s.commit()
    assert [r.testo for r in await _all(sm, "SELECT testo FROM news_testi")] == ["Reuters text"]


async def test_a_text_joins_its_own_story_without_link_or_source_and_the_same_link(env):
    sm, _ = env
    sola = {**dati.news_row("alpaca", "No link, no source", None, None, T), "_testo": ("Own text", "summary")}
    prima = dati.news_row("yahoo", "Fed holds", "https://e.com/fed", "Reuters", T)
    stesso_link = {**dati.news_row("finnhub", "Fed holds rates", "https://e.com/fed", "Yahoo", T),
                   "_testo": ("Link text", "summary")}
    async with sm() as s:
        await dati.write_news(s, [sola, prima])
        await dati.write_news(s, [stesso_link])
        await s.commit()
    assert {r.testo for r in await _all(sm, "SELECT testo FROM news_testi")} == {"Own text", "Link text"}


async def test_upserts_move_updated_at_only_on_a_change(env):
    sm, _ = env
    m = dati.macro_rows("fred", [{"id": "DGS10", "unit": "%", "frequency": "giornaliera", "value": "4.10",
                                  "date": "2026-12-02"}])
    async with sm() as s:
        assert await dati.write_macro(s, m) == 1
        await s.commit()
    first = (await _all(sm, "SELECT updated_at FROM macro_observations"))[0].updated_at
    await asyncio.sleep(0.01)
    async with sm() as s:
        assert await dati.write_macro(s, m) == 0  # the same value: untouched
        await s.commit()
    assert (await _all(sm, "SELECT updated_at FROM macro_observations"))[0].updated_at == first
    revised = dati.macro_rows("fred", [{"id": "DGS10", "value": "4.12", "date": "2026-12-02"}])
    async with sm() as s:
        assert await dati.write_macro(s, revised) == 1
        await s.commit()
    r = (await _all(sm, "SELECT value, updated_at FROM macro_observations"))[0]
    assert r.value == Decimal("4.12") and r.updated_at > first

    ev = dati.forexfactory_rows([{"title": "CPI", "currency": "USD", "time_utc": "2026-12-10T13:30:00Z",
                                  "importance": "high", "forecast": "0.3%", "previous": "0.2%"}])
    async with sm() as s:
        await dati.write_events(s, ev)
        await dati.write_events(s, [{**ev[0], "actual": "0.4%"}])
        await dati.write_events(s, [{**ev[0], "forecast": None}])  # a later read without it keeps it
        await s.commit()
    r = (await _all(sm, "SELECT actual, forecast, previous FROM calendar_events"))[0]
    assert (r.actual, r.forecast, r.previous) == ("0.4%", "0.3%", "0.2%")

    cftc = dati.cftc_rows({"markets": [{"id": "EUR", "report_date": "2026-12-01", "speculators": {"net": -5},
                                        "commercials": {"net": 3}}]})
    q = dati.prediction_rows("polymarket", "fed", [{"question": "Cut?", "probability_pct": "60", "url": "u"}], now=T)
    async with sm() as s:
        assert await dati.write_sentiment(s, cftc) == 1
        assert await dati.write_predictions(s, q) == 1
        assert await dati.write_predictions(s, [{**q[0], "probability_pct": Decimal(65)}]) == 1
        await s.commit()
    assert (await _all(sm, "SELECT data FROM sentiment_points"))[0].data["speculators"] == {"net": -5}
    assert (await _all(sm, "SELECT probability_pct FROM prediction_quotes"))[0].probability_pct == Decimal(65)


async def test_writer_end_to_end_counts_and_pulses(env):
    sm, redis = env
    await pulses.clear(redis)
    w = dati.DataWriter(sm, redis=redis, flush_s=3600)
    w.offer("notizie", [dati.news_row("yahoo", "One", "https://e.com/1", "s", T, ["AAPL"])], "px")
    w.offer("macro", dati.macro_rows("ecb", [{"id": "ESTR", "value": "1.9", "date": "2026-12-02"}]), "ds")
    assert await w.flush() == 2
    day = await redis.hgetall(f"storico:righe:{datetime.now(UTC).date()}")
    assert day == {"notizie": "1", "macro": "1"}
    got = await pulses.counted(redis, pulses.STORICO_D)
    assert ("ds", "macro", "ok", 1) in got and ("px", "notizie", "ok", 1) in got


async def test_macro_backfill_resumes_and_waits_for_the_fred_key(env, monkeypatch):
    sm, redis = env
    from contextlib import asynccontextmanager

    from smtrading.common.errors import ErrorCode, SMTError

    seen = []

    @asynccontextmanager
    async def fake_open(session, sessionmaker, redis_, name):
        seen.append(name)
        if name == "fred":
            raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE, "FRED non configurato", {"reason": "not_configured"})
        yield name

    async def fake_rows(src, source, item):
        if item == "EST":
            raise RuntimeError("boom")
        return [dati.macro_row(source, f"{item}_X", "2001-01", "1.5", "%", "mensile")]

    monkeypatch.setattr(dati_jobs, "open_source", fake_open)
    monkeypatch.setattr(dati_jobs, "backfill_rows", fake_rows)
    results = [await dati_jobs.backfill_one(sm, redis) for _ in range(len(dati_jobs.backfill_items()) + 4)]
    async with sm() as s:
        rows = {(r.source, r.item): r for r in (await s.scalars(select(MacroBackfill))).all()}
    assert rows[("fred", "DGS10")].status == "pending" and rows[("fred", "DGS10")].note == dati_jobs.NO_KEY
    assert rows[("fred", "DGS10")].attempts == 0
    assert rows[("ecb", "FM")].status == "done" and rows[("ecb", "FM")].rows == 1
    assert rows[("ecb", "EST")].status == "error" and rows[("ecb", "EST")].attempts == dati_jobs.MAX_ATTEMPTS
    assert rows[("eurostat", "HICP")].status == "done"
    assert any(r and r["esito"] == "in attesa" for r in results)
    assert (await _all(sm, "SELECT count(*) AS n FROM macro_observations"))[0].n == 7  # 4 ECB + 3 Eurostat


class Settings:
    neurograph_export_url = "http://ng.test/api/dati/smtrading"
    neurograph_export_key = SecretStr("k-0123456789abcdef")
    storico_prezzi = True


async def test_sestante_kinds_are_sent_day_by_day(env):
    sm, redis = env
    day = date(2026, 12, 3)
    async with sm() as s:
        await dati.write_news(s, [dati.news_row("yahoo", "One", "https://e.com/1", "Reuters", T, ["AAPL"])])
        await dati.write_macro(s, dati.macro_rows("ecb", [{"id": "ESTR", "value": "1.9", "date": "2026-12-02"}]))
        await dati.write_events(s, dati.forexfactory_rows([{"title": "CPI", "currency": "USD",
                                                            "time_utc": "2026-12-10T13:30:00Z"}]))
        await s.execute(text("UPDATE news_items SET first_seen_at = :t"), {"t": T})
        await s.execute(text("UPDATE macro_observations SET updated_at = :t"), {"t": T})
        await s.execute(text("UPDATE calendar_events SET updated_at = :t"), {"t": T})
        await ng.save_setting(s, {"on": True, "tipi": ["notizie", "macro", "eventi", "sentimento"]})
        await s.commit()
    requests: list[httpx.Request] = []

    def fake(request):
        requests.append(request)
        return httpx.Response(201, json={"esito": "ok"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(fake)) as http:
        out = await ng.run_storico(datetime(2026, 12, 4, 2, tzinfo=UTC), sessionmaker=sm, http=http, redis=redis,
                                   settings=Settings())
    assert {(x["tipo"], x["giorno"], x["esito"]) for x in out["sent"]} == {
        ("notizie", "2026-12-03", "confirmed"), ("macro", "2026-12-03", "confirmed"),
        ("eventi", "2026-12-03", "confirmed")}  # no sentiment kept: no file
    by = {r.url.path: r for r in requests}
    news = by[f"/api/dati/smtrading/storico/notizie/{day}"]
    assert news.headers["X-SMT-Export-Id"] == f"smtrading:storico/notizie:{day}:1-1"
    row = json.loads(news.content)
    assert row["titolo"] == "One" and row["simboli"] == ["AAPL"] and "summary" not in row
    macro = json.loads(by[f"/api/dati/smtrading/storico/macro/{day}"].content)
    assert macro["serie"] == "ESTR" and macro["valore"] == "1.9" and macro["data"] == "2026-12-02"
    ev = json.loads(by[f"/api/dati/smtrading/storico/eventi/{day}"].content)
    assert ev["tipo"] == "macro" and ev["valuta"] == "USD" and ev["effettivo"] is None
    async with sm() as s:
        st = await ng.status(s, redis)
    assert st["tipi"]["notizie"]["confermati"] == 1 and st["tipi"]["previsioni"]["confermati"] == 0


async def test_services_status_shows_the_kept_data(env):
    sm, redis = env
    async with sm() as s:
        await dati.write_news(s, [dati.news_row("yahoo", "One", "https://e.com/1", "Reuters", T, ["AAPL"])])
        await s.execute(text("INSERT INTO macro_backfill (source, item, status, rows) VALUES "
                             "('ecb', 'FM', 'done', 100), ('ecb', 'EST', 'error', 0)"))
        await s.commit()
    await redis.hset(f"storico:righe:{datetime.now(UTC).date()}", mapping={"notizie": 4})
    await redis.set(dati_jobs.STATE_KEY, json.dumps({"notizie": {"at": T.isoformat(), "simboli": ["AAPL"]}}))
    async with sm() as s:
        st = await storico_status(s, redis, settings=Settings())
    d = st["dati"]
    assert d["tipi"]["notizie"]["righe"] == 1 and d["tipi"]["notizie"]["byte"] > 0
    assert d["tipi"]["notizie"]["ultima_scrittura"] and d["tipi"]["macro"]["righe"] == 0
    assert d["righe_oggi"]["notizie"] == 4 and d["lavoro"]["notizie"]["simboli"] == ["AAPL"]
    assert d["recupero_macro"] == {"voci": 19, "fatte": 1, "in_errore": 1, "da_fare": 17, "righe": 100}


async def test_0064_down_and_up(fresh_db):
    engine = make_engine(fresh_db)

    async def run(sql):
        async with engine.begin() as conn:
            res = await conn.execute(text(sql))
            return res.all() if res.returns_rows else None

    await run("INSERT INTO storico_sends (tipo, giorno, status) VALUES ('notizie', '2026-12-01', 'confirmed'), "
              "('1d', '2026-12-01', 'confirmed')")
    await asyncio.to_thread(_alembic, fresh_db, "downgrade", "0063")
    assert await run("SELECT tipo FROM storico_sends") == [("1d",)]
    assert await run("SELECT to_regclass('news_items') IS NULL") == [(True,)]
    await asyncio.to_thread(_alembic, fresh_db, "upgrade", "head")
    assert await run("SELECT to_regclass('news_items') IS NOT NULL, to_regclass('macro_backfill') IS NOT NULL") \
        == [(True, True)]
    assert await run("SELECT count(*) FROM pg_indexes WHERE indexname = 'ix_news_items_title_fts'") == [(1,)]
    await engine.dispose()


async def test_mcp_tools_read_the_kept_data(mcp_server, mcp_call):
    engine = make_engine(mcp_server.db_url)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    now = datetime.now(UTC)
    async with sm() as s:
        await dati.write_news(s, [
            dati.news_row("yahoo", "Apple beats estimates", "https://e.com/1", "Reuters", now - timedelta(hours=2),
                          ["AAPL"]),
            dati.news_row("gdelt", "Fed holds rates", "https://e.com/2", "e.com", now - timedelta(hours=1))])
        await dati.write_macro(s, [dati.macro_row("fred", "DGS10", (now - timedelta(days=d)).date().isoformat(),
                                                  f"4.{d}", "%", "giornaliera") for d in range(1, 4)])
        await dati.write_sentiment(s, dati.feargreed_rows({"history": [
            {"date": now.date().isoformat(), "value": 20, "classification": "Extreme Fear"}]}))
        await dati.write_predictions(s, dati.prediction_rows("polymarket", "fed", [
            {"question": "Cut in December?", "probability_pct": "70", "url": "u", "volume_24h": 5}]))
        await dati.write_events(s, dati.forexfactory_rows([
            {"title": "CPI", "currency": "USD", "importance": "high",
             "time_utc": (now + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ"), "forecast": "0.3%"},
            {"title": "Bank holiday", "currency": "EUR", "importance": "holiday",
             "time_utc": (now + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")}]))
        await s.commit()
    await engine.dispose()

    async def call(tool, args):
        return await mcp_call(mcp_server.url, mcp_server.token, tool, args)

    err, out = await call("get_news_history", {"symbol": "aapl"})
    assert not err, out
    assert [i["title"] for i in out["items"]] == ["Apple beats estimates"] and out["items"][0]["site"] == "Reuters"
    err, out = await call("get_news_history", {"query": "fed rates", "limit": "5"})
    assert not err and [i["title"] for i in out["items"]] == ["Fed holds rates"]
    err, out = await call("get_news_history", {"since": "2026-13-01"})
    assert err and out["details"]["field"] == "since"
    err, out = await call("get_macro_history", {"series": "dgs10, NOPE"})
    assert not err, out
    assert [p["value"] for p in out["series"][0]["points"]] == ["4.3", "4.2", "4.1"]
    assert out["missing"] == ["NOPE"] and out["available"][0]["series"] == "DGS10"
    err, out = await call("get_sentiment_history", {"series": "fear_greed"})
    assert not err and out["series"][0]["points"][0]["label"] == "Extreme Fear"
    err, out = await call("get_sentiment_history", {"topic": "FED", "query": "december"})
    assert not err and out["quotes"][0]["probability_pct"] == "70"
    err, out = await call("get_sentiment_history", {"topic": "weather"})
    assert err and out["details"]["field"] == "topic"
    err, out = await call("get_events_history", {"kind": "macro", "currency": "usd", "min_importance": "high"})
    assert not err and [e["title"] for e in out["events"]] == ["CPI"] and out["events"][0]["forecast"] == "0.3%"
    err, out = await call("get_events_history", {"kind": "party"})
    assert err and out["details"]["field"] == "kind"


async def test_news_text_stored_once_in_news_testi(env):
    sm, _ = env
    a = dati.news_row("finnhub", "Tesla cuts outlook", "https://e.com/t1", "x", T, ["TSLA"],
                      testo=("First text", "summary"))
    b = dati.news_row("alpaca", "Tesla cuts outlook", "https://e.com/t1", "x", T, ["TSLA"],
                      testo=("Second text", "content"))
    c = dati.news_row("yahoo", "Apple news", "https://e.com/a1", "x", T)
    async with sm() as s:
        await dati.write_news(s, [a, c])
        await dati.write_news(s, [b])
        await s.commit()
    rows = await _all(sm, "SELECT n.title, t.testo, t.fonte, t.provider FROM news_testi t "
                          "JOIN news_items n ON n.id = t.news_id")
    assert [tuple(r) for r in rows] == [("Tesla cuts outlook", "First text", "summary", "finnhub")]


async def test_news_text_added_to_a_story_kept_without_one(env):
    sm, _ = env
    async with sm() as s:
        await dati.write_news(s, [dati.news_row("yahoo", "Nvidia deal", "https://e.com/n1", "x", T)])
        await dati.write_news(s, [dati.news_row("finnhub", "Nvidia deal", "https://e.com/n1", "x", T,
                                                testo=("Text", "summary"))])
        await s.commit()
    rows = await _all(sm, "SELECT testo, provider FROM news_testi")
    assert [tuple(r) for r in rows] == [("Text", "finnhub")]
