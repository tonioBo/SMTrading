"""One classification round (or a backfill batch): the news not read yet for the current version, through the
`local_llm` connector, one row each; the round stops at the first failure and keeps the rest for the next one."""

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.common.db import make_engine
from smtrading.connectors.models import Connector
from smtrading.datasources import gateway
from smtrading.flow import pulses
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.newsllm import classify
from smtrading.newsllm.models import NewsClassification, NewsFactMember, NewsText
from smtrading.newsllm.settings import current_version
from smtrading.storico.dati_models import NewsRow

NOW = datetime(2026, 12, 8, 21, 0, tzinfo=UTC)


def answer(simbolo="TSLA", tipo="giudizio_analisti", direzione="negativa", grave=False, imp=3, riassunto="",
           titoli=None) -> str:
    return json.dumps({"motivo": "Downgrade", "riassunto": riassunto, "simbolo": simbolo, "titoli": titoli or [],
                       "tipo": tipo, "direzione": direzione, "grave_negativa": grave, "importanza": imp})


@pytest.fixture
async def env(fresh_db, redis_url, monkeypatch):
    for k, v in (("DATABASE_URL", fresh_db), ("REDIS_URL", redis_url), ("MASTER_KEY", "test-master-key"),
                 ("ADMIN_EMAIL", "admin@example.com"), ("ADMIN_PASSWORD", "test-password")):
        monkeypatch.setenv(f"SMT_{k}", v)
    engine = make_engine(fresh_db)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    redis = Redis.from_url(redis_url)
    await pulses.clear(redis)
    calls: list[dict] = []
    replies: list = []
    probe = {"down": False, "running": [], "models": ["qwen3-4b-instruct-2507"]}

    def handler(req: httpx.Request) -> httpx.Response:
        if probe["down"]:
            raise httpx.ConnectError("refused")
        if req.url.path == "/running":
            return httpx.Response(200, json={"running": probe["running"]})
        if req.url.path == "/v1/models":
            return httpx.Response(200, json={"object": "list", "data": [{"id": m} for m in probe["models"]]})
        calls.append(json.loads(req.content))
        r = replies.pop(0) if replies else answer()
        if isinstance(r, Exception):
            raise r
        if isinstance(r, httpx.Response):
            return r
        return httpx.Response(200, json={"choices": [{"message": {"content": r}}]})

    monkeypatch.setattr(gateway, "client_factory",
                        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    async with sm() as s:
        (await s.get(Connector, "local_llm")).enabled = True
        s.add(Instrument(symbol="TSLA", name="Tesla, Inc.", asset_class=AssetClass.us_equity, market="NASDAQ",
                         currency="USD"))
        await s.commit()

    class Env:
        pass

    e = Env()
    e.sm, e.redis, e.calls, e.replies, e.probe = sm, redis, calls, replies, probe

    async def news(title, published, seen=None, tags=("BNP.PA",)) -> int:
        async with sm() as s:
            row = NewsRow(link_key=f"lk-{title}", title_key=f"tk-{title}", title=title, provider="yahoo",
                          published_at=published, first_seen_at=seen or published, symbols=list(tags),
                          link=f"https://example.test/{len(title)}")
            s.add(row)
            await s.commit()
            return row.id

    e.news = news
    yield e
    await pulses.clear(redis)
    await redis.aclose()
    await engine.dispose()


async def rows(sm) -> list[NewsClassification]:
    async with sm() as s:
        return list((await s.scalars(select(NewsClassification).order_by(NewsClassification.id))).all())


async def test_round_classifies_newest_first_and_writes_rows(env):
    old = await env.news("Tesla Falls 3% as BNP Paribas Downgrades", NOW - timedelta(hours=3))
    mid = await env.news("BNP Paribas cuts Tesla to Underperform", NOW - timedelta(hours=2))
    new = await env.news("Tesla Stock news today", NOW - timedelta(hours=1))
    res = await classify.classify_batch(env.sm, env.redis, recent=True, now=NOW, limit=2)
    assert (res.classified, res.errors, res.unreachable) == (2, 0, False)
    got = await rows(env.sm)
    assert [r.news_id for r in got] == [new, mid] and old not in {r.news_id for r in got}
    assert res.rows == [r.id for r in got]
    r = got[1]
    async with env.sm() as s:
        version = await current_version(s)
    assert r.version == version and r.model == "qwen3-4b-instruct-2507" and r.esito == "ok"
    assert (r.simbolo_modello, r.simbolo, r.tipo, r.direzione, r.importanza) == (
        "TSLA", "TSLA", "giudizio_analisti", "negativa", 3)
    assert r.grave_modello is False and r.grave_regola is True and r.seconds is not None
    assert len(env.calls) == 2 and env.calls[0]["model"] == "qwen3-4b-instruct-2507"
    assert "Etichette della fonte: BNP.PA" in env.calls[0]["messages"][-1]["content"]
    assert await pulses.counted(env.redis, pulses.NEWS_LLM) == [("nuove", "ok", 2)]
    async with env.sm() as s:
        assert await classify.queue_length(s, version, NOW) == 1


async def test_round_stops_at_first_failure_and_keeps_queue(env):
    for h in (1, 2, 3):
        await env.news(f"Tesla news {h}", NOW - timedelta(hours=h))
    env.replies.extend([answer(), httpx.ConnectError("refused")])
    res = await classify.classify_batch(env.sm, env.redis, recent=True, now=NOW, limit=10)
    assert res.classified == 1 and res.unreachable is True and res.error
    assert len(env.calls) == 2  # never a third call after the failure
    async with env.sm() as s:
        assert len(await classify.pending_news(s, await current_version(s), recent=True, now=NOW,
                                               limit=10)) == 2
        conn = await s.get(Connector, "local_llm")
    assert conn.health_status == "error"
    # the river lights the GPU at each classified news, not once at the round's end (Matteo
    # 10/12: «non vedo accendersi la gpu quando lavora»), then the failure on its own
    assert sorted(await pulses.counted(env.redis, pulses.NEWS_LLM)) == [
        ("nuove", "error", 1), ("nuove", "ok", 1)]


async def test_bad_answer_is_an_error_row(env):
    await env.news("Tesla news", NOW - timedelta(hours=1))
    env.replies.append("non json")
    res = await classify.classify_batch(env.sm, env.redis, recent=True, now=NOW, limit=10)
    assert (res.classified, res.errors, res.unreachable) == (0, 1, False)
    [r] = await rows(env.sm)
    assert r.esito == "errore" and r.errore and r.tipo is None
    again = await classify.classify_batch(env.sm, env.redis, recent=True, now=NOW, limit=10)
    assert again.classified == again.errors == 0 and len(env.calls) == 1


async def test_a_request_rejected_for_one_news_is_an_error_row(env):
    """llama-swap answers 400 for one headline (context, grammar) while the model is configured: that news gets an
    `errore` row and the round goes on — it must not stop every round and the backfill at that item."""
    await env.news("Tesla news 1", NOW - timedelta(hours=2))
    await env.news("Tesla news 2", NOW - timedelta(hours=1))
    env.replies.append(httpx.Response(400, json={"error": "context too long"}))
    res = await classify.classify_batch(env.sm, env.redis, recent=True, now=NOW, limit=10)
    assert (res.classified, res.errors, res.unreachable, res.error) == (1, 1, False, None)
    err = [r for r in await rows(env.sm) if r.esito == "errore"]
    assert len(err) == 1 and "HTTP 400" in err[0].errore


async def test_a_rejection_for_a_model_llama_swap_lacks_stops_the_round(env):
    """The same 400 when llama-swap does not serve the model (config mistake): no error rows, the round stops as
    «not reachable» and the queue stays for when the config is fixed."""
    await env.news("Tesla news 1", NOW - timedelta(hours=2))
    await env.news("Tesla news 2", NOW - timedelta(hours=1))
    env.probe["models"] = ["altro-modello"]
    env.replies.extend([httpx.Response(400, json={"error": "no model"})] * 2)
    res = await classify.classify_batch(env.sm, env.redis, recent=True, now=NOW, limit=10)
    assert res.unreachable is True and res.errors == 0 and "llama-swap" in (res.error or "")
    assert await rows(env.sm) == []


async def test_connector_off_makes_no_call(env):
    await env.news("Tesla news", NOW - timedelta(hours=1))
    async with env.sm() as s:
        (await s.get(Connector, "local_llm")).enabled = False
        await s.commit()
    res = await classify.classify_batch(env.sm, env.redis, recent=True, now=NOW, limit=10)
    assert res.classified == 0 and res.unreachable is False and env.calls == []


async def test_backfill_takes_only_older_news(env):
    recent = await env.news("Tesla recent", NOW - timedelta(hours=5))
    old = await env.news("Tesla old", NOW - timedelta(days=30), seen=NOW - timedelta(days=30))
    res = await classify.classify_batch(env.sm, env.redis, recent=False, now=NOW, limit=10)
    assert res.classified == 1 and [r.news_id for r in await rows(env.sm)] == [old]
    assert recent not in {r.news_id for r in await rows(env.sm)}
    assert await pulses.counted(env.redis, pulses.NEWS_LLM) == [("recupero", "ok", 1)]


async def test_the_bank_giving_the_rating_is_never_the_subject(env):
    """Live round of 09/12: «BNP Paribas cuts Tesla to Underperform», tagged BNP.PA, read as BNP.PA. On an analyst's
    rating the firm cited right before the verb is replaced by the company named after it (here from the catalog),
    or dropped when there is none; the same symbol on another kind of news stays."""
    async with env.sm() as s:
        s.add(Instrument(symbol="BNP.PA", name="BNP Paribas SA", asset_class=AssetClass.eu_equity, market="EPA",
                         currency="EUR"))
        s.add(Instrument(symbol="TSLT", name="T-Rex 2X Long Tesla Daily Target ETF",
                         asset_class=AssetClass.us_equity, market="NASDAQ", currency="USD"))
        await s.commit()
    cut = await env.news("BNP Paribas cuts Tesla to Underperform after SpaceX talks",
                         NOW - timedelta(hours=1))
    vague = await env.news("BNP Paribas Sends Brutal Warning on Some Stocks", NOW - timedelta(hours=2))
    own = await env.news("BNP Paribas raises its dividend after record profit", NOW - timedelta(hours=3))
    env.replies.extend([answer(simbolo="BNP.PA"), answer(simbolo="BNP.PA"),
                        answer(simbolo="BNP.PA", tipo="capitale_dividendi", direzione="positiva")])
    res = await classify.classify_batch(env.sm, env.redis, recent=True, now=NOW, limit=10)
    assert res.classified == 3
    got = {r.news_id: r for r in await rows(env.sm)}
    assert (got[cut].simbolo_modello, got[cut].simbolo) == ("BNP.PA", "TSLA")
    assert got[cut].grave_regola is True
    assert (got[vague].simbolo_modello, got[vague].simbolo) == ("BNP.PA", None)
    assert got[own].simbolo == "BNP.PA"


async def test_rating_subject_prefers_a_provider_tag(env):
    """Two catalog names start with «Ford»: alone they would be ambiguous, the provider's tag decides."""
    async with env.sm() as s:
        for sym, name in (("BARC.L", "Barclays PLC"), ("F", "Ford Motor Company"), ("FMCC", "Ford Credit Trust")):
            s.add(Instrument(symbol=sym, name=name, asset_class=AssetClass.us_equity, market="NYSE", currency="USD"))
        await s.commit()
    await env.news("Barclays cuts Ford to Underweight after weak margins", NOW - timedelta(hours=1),
                   tags=("BARC.L", "F"))
    env.replies.append(answer(simbolo="BARC.L"))
    await classify.classify_batch(env.sm, env.redis, recent=True, now=NOW, limit=10)
    [r] = await rows(env.sm)
    assert (r.simbolo_modello, r.simbolo) == ("BARC.L", "F")


async def test_a_source_tag_alone_does_not_verify(env):
    """Live round of 09/12: «Ducommun…» tagged AIR.PA, read as AIR.PA. The headline must name the company too."""
    async with env.sm() as s:
        s.add(Instrument(symbol="AIR.PA", name="Airbus SE", asset_class=AssetClass.eu_equity, market="EPA",
                         currency="EUR"))
        await s.commit()
    duco = await env.news("Ducommun: 3 Key Takeaways for Investors", NOW - timedelta(hours=1), tags=("AIR.PA",))
    airbus = await env.news("Airbus deliveries beat forecasts", NOW - timedelta(hours=2), tags=("AIR.PA",))
    env.replies.extend([answer(simbolo="AIR.PA", tipo="altro"), answer(simbolo="AIR.PA", tipo="altro")])
    await classify.classify_batch(env.sm, env.redis, recent=True, now=NOW, limit=10)
    got = {r.news_id: r for r in await rows(env.sm)}
    assert (got[duco].simbolo_modello, got[duco].simbolo) == ("AIR.PA", None)
    assert got[airbus].simbolo == "AIR.PA"


async def test_gold_set_symbols_resolved_by_name_brand_and_share_class(env):
    """Gold set of 11/12: grave news whose company the check lost (the model's CART for Carter's, MOG for MOG-A, the
    English «Munich Re» for MUV2.DE) or a wrong tag it accepted (ADP for «Groupe ADP»). The catalog decides: the
    rated company named after the verb, the share class, the brand."""
    async with env.sm() as s:
        for sym, name in (("CART", "Maplebear Inc."), ("CRI", "Carter's, Inc."), ("WFC", "Wells Fargo & Company"),
                          ("MOG-A", "Moog Inc."), ("JPM", "JPMorgan Chase & Co."),
                          ("MUV2.DE", "Münchener Rückversicherungs-Gesellschaft Aktiengesellschaft in München"),
                          ("ADP", "Automatic Data Processing, Inc."), ("ADP.PA", "Aeroports de Paris SA")):
            s.add(Instrument(symbol=sym, name=name, asset_class=AssetClass.us_equity, market="NYSE", currency="USD"))
        await s.commit()
    carter = await env.news("Wells Fargo Downgrades Carter's to Underweight", NOW - timedelta(hours=1), tags=("WFC",))
    moog = await env.news("JPMorgan Chase Downgrades Moog Inc. to Neutral", NOW - timedelta(hours=2), tags=("JPM",))
    munich = await env.news("Munich Re Expects Net Profit to Fall Next Year", NOW - timedelta(hours=3),
                            tags=("MUV2.DE",))
    adp = await env.news("Jefferies Upgrades Groupe ADP to 'Buy'", NOW - timedelta(hours=4), tags=("ADP",))
    env.replies.extend([answer(simbolo="CART", grave=True), answer(simbolo="MOG", grave=True),
                        answer(simbolo="MUV2.DE", tipo="stime_guidance", grave=True),
                        answer(simbolo="ADP", direzione="positiva")])
    await classify.classify_batch(env.sm, env.redis, recent=True, now=NOW, limit=10)
    got = {r.news_id: r for r in await rows(env.sm)}
    assert (got[carter].simbolo_modello, got[carter].simbolo, got[carter].grave_regola) == ("CART", "CRI", True)
    assert got[moog].simbolo == "MOG-A"
    assert (got[munich].simbolo, got[munich].grave_regola) == ("MUV2.DE", True)
    assert (got[adp].simbolo_modello, got[adp].simbolo) == ("ADP", "ADP.PA")


async def test_round_uses_the_model_chosen_for_the_classification(env):
    """«Elaborazioni GPU» → model of the classification (10/12): the request, the row and the version are that model's;
    a hybrid thinking model is asked without thinking and its empty <think> block does not spoil the card."""
    from smtrading.newsllm import settings

    async with env.sm() as s:
        await settings.save_models(s, {"classificazione": "qwen3-14b", "podcast": "qwen3.6-35b-a3b"})
        await s.commit()
    env.replies.append("<think>\n\n</think>\n\n" + answer())
    await env.news("BNP Paribas cuts Tesla to Underperform", NOW - timedelta(hours=1))
    res = await classify.classify_batch(env.sm, env.redis, recent=True, now=NOW, limit=5)
    assert (res.classified, res.errors) == (1, 0)
    assert res.version.endswith("|qwen3-14b")
    assert env.calls[0]["model"] == "qwen3-14b"
    assert env.calls[0]["chat_template_kwargs"] == {"enable_thinking": False}
    (row,) = await rows(env.sm)
    assert (row.model, row.version, row.esito, row.simbolo) == ("qwen3-14b", res.version, "ok", "TSLA")


async def test_titoli_verified_riassunto_stored_and_fact_given(env):
    async with env.sm() as s:
        s.add(Instrument(symbol="F", name="Ford Motor Company", asset_class=AssetClass.us_equity, market="NYSE",
                         currency="USD"))
        await s.commit()
    nid = await env.news("Tesla cuts prices, pressuring Ford", NOW - timedelta(hours=1), tags=("TSLA",))
    env.replies.append(answer(riassunto="Tesla taglia i prezzi e mette pressione su Ford.", titoli=[
        {"simbolo": "TSLA", "ruolo": "principale", "direzione": "negativa"},
        {"simbolo": "F", "ruolo": "concorrente", "direzione": "negativa"},
        {"simbolo": "GM", "ruolo": "concorrente", "direzione": "negativa"}]))
    await classify.classify_batch(env.sm, env.redis, mode="giro", now=NOW, limit=5)
    [r] = await rows(env.sm)
    assert r.riassunto == "Tesla taglia i prezzi e mette pressione su Ford."
    assert r.titoli == [{"simbolo": "TSLA", "ruolo": "principale", "direzione": "negativa"},
                        {"simbolo": "F", "ruolo": "concorrente", "direzione": "negativa"}]
    assert r.simboli == ["TSLA", "F"] and r.titoli_scartati == 1 and r.corrente is True
    async with env.sm() as s:
        m = await s.get(NewsFactMember, nid)
    assert m is not None and m.simbolo == "TSLA"


async def test_text_goes_in_the_question(env):
    nid = await env.news("Tesla cuts outlook", NOW - timedelta(hours=1), tags=("TSLA",))
    async with env.sm() as s:
        s.add(NewsText(news_id=nid, testo="Tesla lowered its delivery outlook.", fonte="summary", provider="finnhub"))
        await s.commit()
    await classify.classify_batch(env.sm, env.redis, mode="giro", now=NOW, limit=5)
    assert env.calls[0]["messages"][-1]["content"].endswith("Testo: Tesla lowered its delivery outlook.")


async def _old_reading(env, title, version="r2-libero-2|qwen3-4b-instruct-2507", esito="ok"):
    nid = await env.news(title, NOW - timedelta(days=20), seen=NOW - timedelta(days=20), tags=("TSLA",))
    async with env.sm() as s:
        s.add(NewsClassification(news_id=nid, version=version, model="qwen3-4b-instruct-2507", esito=esito,
                                 tipo="altro" if esito == "ok" else None, corrente=esito == "ok",
                                 classified_at=NOW - timedelta(days=19)))
        await s.commit()
    return nid


async def test_old_version_stays_current_until_reread(env):
    """A new prompt version: the old reading stays current; the past news already read go to the ripasso, the never
    read ones to the arrears (recupero), the recent ones to the round."""
    read = await _old_reading(env, "Tesla old read")
    failed = await _old_reading(env, "Tesla old failed", esito="errore")
    never = await env.news("Tesla old never", NOW - timedelta(days=20), seen=NOW - timedelta(days=20))
    async with env.sm() as s:
        v = await current_version(s)
        assert {n.id for n in await classify.pending_news(s, v, mode="recupero", now=NOW, limit=10)} == {
            failed, never}
        assert [n.id for n in await classify.pending_news(s, v, mode="ripasso", now=NOW, limit=10)] == [read]
        assert await classify.backlog_length(s, v, NOW) == 2 and await classify.ripasso_length(s, v, NOW) == 1
        cur = await s.scalar(select(NewsClassification).where(NewsClassification.news_id == read,
                                                              NewsClassification.corrente.is_(True)))
    assert cur.version.startswith("r2-")
    res = await classify.classify_batch(env.sm, env.redis, mode="ripasso", now=NOW, limit=10)
    assert res.classified == 1 and res.rows == []  # a ripasso row never goes to the sentinel
    got = [r for r in await rows(env.sm) if r.news_id == read]
    assert {r.version.split("|")[0]: r.corrente for r in got} == {"r2-libero-2": False, "r3-arricchito-1": True}
    assert await pulses.counted(env.redis, pulses.NEWS_LLM) == [("ripasso", "ok", 1)]


async def test_error_in_ripasso_keeps_old_current(env):
    read = await _old_reading(env, "Tesla old read")
    env.replies.append("non json")
    res = await classify.classify_batch(env.sm, env.redis, mode="ripasso", now=NOW, limit=10)
    assert res.errors == 1
    got = {r.version.split("|")[0]: (r.esito, r.corrente) for r in await rows(env.sm) if r.news_id == read}
    assert got == {"r2-libero-2": ("ok", True), "r3-arricchito-1": ("errore", False)}
    async with env.sm() as s:
        assert await classify.ripasso_length(s, await current_version(s), NOW) == 0  # not asked again


async def test_a_failing_fact_assignment_keeps_the_reading(env, monkeypatch):
    """Review: the fact is assigned in its own short transaction after the reading is stored; a failure there
    (or a slow model confirming doubtful pairs) does not roll back nor hold the reading."""
    from smtrading.newsllm import fatti

    async def boom(*a, **kw):
        raise RuntimeError("db hiccup")

    monkeypatch.setattr(fatti, "assign", boom)
    nid = await env.news("BNP Paribas cuts Tesla to Underperform", NOW - timedelta(hours=1))
    res = await classify.classify_batch(env.sm, env.redis, recent=True, now=NOW, limit=5)
    assert res.classified == 1
    [r] = await rows(env.sm)
    assert r.news_id == nid and r.esito == "ok" and r.corrente is True


async def test_each_queue_takes_its_turn_on_the_card_with_its_own_job(env, monkeypatch):
    """The round asks as «classificazione» (the news: first in the GPU's queue), the night's queues as «recupero» /
    «ripasso» (behind everything), always with the classification's model (newsllm.regista)."""
    import contextlib

    from smtrading.newsllm import regista

    seen = []
    real = regista.turno

    @contextlib.asynccontextmanager
    async def turno(redis, lavoro, modello, **kw):
        seen.append((lavoro, modello))
        async with real(redis, lavoro, modello, **kw):
            yield

    monkeypatch.setattr(regista, "turno", turno)
    await env.news("Tesla news today", NOW - timedelta(hours=1))
    await env.news("Tesla news of last week", NOW - timedelta(days=5))
    await classify.classify_batch(env.sm, env.redis, mode="giro", now=NOW, limit=5)
    await classify.classify_batch(env.sm, env.redis, mode="recupero", now=NOW, limit=5)
    assert seen == [("classificazione", "qwen3-4b-instruct-2507"), ("recupero", "qwen3-4b-instruct-2507")]
    assert (await regista.stato(env.redis))["in_corso"] == []


async def test_a_round_skipped_for_the_bench_is_busy_not_unreachable(env):
    """While the bench holds the card the round gives up at once (skip and retry, never piling up): no call to the
    PC, the news stay in the queue, the connector's health and the river are left alone."""
    from smtrading.newsllm import regista

    await env.news("Tesla news today", NOW - timedelta(hours=1))
    async with regista.banco_esclusivo(env.redis, "modelli-valuta"):
        res = await classify.classify_batch(env.sm, env.redis, mode="giro", now=NOW, limit=5)
    assert res.occupata is True and res.unreachable is False and "banco di prova" in res.error
    assert env.calls == [] and res.classified == 0
    async with env.sm() as s:
        assert (await s.get(Connector, "local_llm")).health_status != "error"
    assert await pulses.counted(env.redis, pulses.NEWS_LLM) == []


async def test_a_summary_with_chinese_words_is_asked_again_once_then_dropped(env):
    """E9 (13/12, «Un漏洞 su Coinbase»): a reading whose Italian text holds CJK characters is asked once more with the
    reminder; a good second answer is stored, a second foreign one stores the reading without its foreign texts."""
    from smtrading.newsllm.prompt import ITALIAN_ONLY

    first = await env.news("Tesla hack drains wallets", NOW - timedelta(hours=1))
    env.replies += [answer(riassunto="Un漏洞 su Tesla"), answer(riassunto="Una falla su Tesla")]
    res = await classify.classify_batch(env.sm, env.redis, recent=True, now=NOW, limit=1)
    assert (res.classified, res.errors) == (1, 0)
    assert len(env.calls) == 2
    assert not env.calls[0]["messages"][-1]["content"].endswith(ITALIAN_ONLY)
    assert env.calls[1]["messages"][-1]["content"].endswith(ITALIAN_ONLY)
    [r] = await rows(env.sm)
    assert (r.news_id, r.riassunto, r.motivo) == (first, "Una falla su Tesla", "Downgrade")

    second = await env.news("Tesla cuts price again", NOW - timedelta(minutes=30))
    bad = json.loads(answer(riassunto="Tesla taglia i prezzi per可持续"))
    env.replies += [json.dumps({**bad, "motivo": "potere di定价"}), json.dumps({**bad, "motivo": "potere di定价"})]
    res = await classify.classify_batch(env.sm, env.redis, recent=True, now=NOW, limit=1)
    assert res.classified == 1 and len(env.calls) == 4  # asked again once, never more
    r = (await rows(env.sm))[-1]
    assert r.news_id == second and r.esito == "ok"
    assert (r.riassunto, r.motivo) == (None, None)  # dropped: better missing than half Chinese
    assert (r.simbolo, r.tipo, r.importanza) == ("TSLA", "giudizio_analisti", 3)  # the reading stands
