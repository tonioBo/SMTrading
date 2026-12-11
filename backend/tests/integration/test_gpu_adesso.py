"""The panel «Adesso» of «Elaborazioni GPU» (owner 09/12): the live records of the running GPU jobs (Redis, cleared at
their end), the podcast's phases, and `GET /api/elaborazioni-gpu/adesso` (viewer-readable; asks llama-swap whether the model works, never makes it load it)."""

# ruff: noqa: F811  (the `env` fixtures, imported then requested)

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from redis.asyncio import Redis
from test_admin_users import env  # noqa: F401
from test_newsllm_classify import NOW, answer
from test_newsllm_classify import env as cenv  # noqa: F401

from smtrading.admin.gpu_adesso import ARCHIVE_KEY, BUSY_KEY, stima_fine
from smtrading.connectors.models import Connector
from smtrading.datasources import gateway
from smtrading.newsllm import adesso, classify
from smtrading.newsllm.models import NewsClassification
from smtrading.newsllm.settings import current_version, save_state
from smtrading.podcast import servizio
from smtrading.risk.models import AppSetting
from smtrading.storico.dati_models import NewsRow

# -- the records -------------------------------------------------------------------------


@pytest.fixture
async def redis(redis_url):
    r = Redis.from_url(redis_url)
    for lavoro in adesso.LAVORI:
        await adesso.finisci(r, lavoro)
    yield r
    for lavoro in adesso.LAVORI:
        await adesso.finisci(r, lavoro)
    await r.aclose()


async def test_record_written_advanced_and_cleared(redis):
    await adesso.inizia(redis, "giro", totale=3)
    await adesso.avanza(redis, "giro", fatti=2)
    [rec] = await adesso.leggi(redis)
    assert (rec["lavoro"], rec["fatti"], rec["totale"]) == ("giro", 2, 3) and rec["iniziato_at"]
    assert 0 < await redis.ttl(adesso.PREFIX + "giro") <= adesso.TTL_S["giro"]
    await adesso.finisci(redis, "giro")
    assert await adesso.leggi(redis) == []
    await adesso.avanza(redis, "giro", fatti=3)  # never brings a cleared record back
    assert await adesso.leggi(redis) == []


async def test_nothing_raises_without_redis():
    await adesso.inizia(None, "giro", totale=1)
    await adesso.avanza(None, "giro", fatti=1)
    await adesso.finisci(None, "giro")

    class Broken:
        async def get(self, *_):
            raise ConnectionError("down")

        set = delete = get

    await adesso.inizia(Broken(), "giro", totale=1)
    await adesso.avanza(Broken(), "giro", fatti=1)
    await adesso.finisci(Broken(), "giro")
    assert await adesso.leggi(Broken()) == []


async def test_podcast_phases_and_cleared_on_failure(redis):
    seen = []

    @adesso.seguito
    async def fake(sm, r, qs, http, ed, now, **kw):
        seen.append(await adesso.leggi(r))
        await adesso.avanza(r, "podcast", fase="voce")
        seen.append(await adesso.leggi(r))
        raise RuntimeError("voce giù")

    with pytest.raises(RuntimeError):
        await fake(None, redis, None, None, SimpleNamespace(codice="usa"), NOW, invia=True)
    assert [(x[0]["fase"], x[0]["edizione"]) for x in seen] == [("fatti", "usa"), ("voce", "usa")]
    assert await adesso.leggi(redis) == []


def test_genera_is_followed():
    assert getattr(servizio.genera, "__wrapped__", None) is not None


async def test_round_writes_progress_per_news_and_clears(cenv, monkeypatch):
    for h in (1, 2, 3):
        await cenv.news(f"Tesla news {h}", NOW - timedelta(hours=h))
    seen = []
    real = classify._read_one

    async def spy(*a, **kw):
        seen.append(await adesso.leggi(cenv.redis))
        return await real(*a, **kw)

    monkeypatch.setattr(classify, "_read_one", spy)
    res = await classify.classify_batch(cenv.sm, cenv.redis, recent=True, now=NOW, limit=10)
    assert res.classified == 3
    assert [(r[0]["lavoro"], r[0]["fatti"], r[0]["totale"]) for r in seen] == [("giro", 0, 3), ("giro", 1, 3),
                                                                               ("giro", 2, 3)]
    assert await adesso.leggi(cenv.redis) == []


async def test_backfill_batch_is_recupero_and_cleared_after_a_failure(cenv, monkeypatch):
    for h in (50, 51):
        await cenv.news(f"Old news {h}", NOW - timedelta(hours=h))
    cenv.replies.extend([answer(), httpx.ConnectError("refused")])
    seen = []
    real = classify._read_one

    async def spy(*a, **kw):
        seen.append(await adesso.leggi(cenv.redis))
        return await real(*a, **kw)

    monkeypatch.setattr(classify, "_read_one", spy)
    res = await classify.classify_batch(cenv.sm, cenv.redis, recent=False, now=NOW, limit=10)
    assert res.unreachable and seen[0][0]["lavoro"] == "recupero"
    assert await adesso.leggi(cenv.redis) == []


async def test_ripasso_batch_shows_the_archive_left(cenv, monkeypatch):
    from smtrading.newsllm.models import NewsClassification as NC

    for h in (60, 61):
        nid = await cenv.news(f"Read by r2 {h}", NOW - timedelta(hours=h))
        async with cenv.sm() as s:
            s.add(NC(news_id=nid, version="r2-libero-2|qwen3-4b-instruct-2507", model="m", esito="ok",
                     tipo="altro", corrente=True))
            await s.commit()
    seen = []
    real = classify._read_one

    async def spy(*a, **kw):
        seen.append(await adesso.leggi(cenv.redis))
        return await real(*a, **kw)

    monkeypatch.setattr(classify, "_read_one", spy)
    res = await classify.classify_batch(cenv.sm, cenv.redis, mode="ripasso", now=NOW, limit=1)
    assert res.classified == 1
    assert [(r[0]["lavoro"], r[0]["fatti"], r[0]["totale"]) for r in seen] == [("ripasso", 0, 2)]
    assert await adesso.leggi(cenv.redis) == []


# -- the endpoint ------------------------------------------------------------------------


async def _client(env, role="viewer"):
    email, _ = await env.add_user(role)
    return await env.client(email)


MODEL = "qwen3-4b-instruct-2507"


@pytest.fixture
async def no_pc(monkeypatch, redis_url):
    """A fake llama-swap: `pc.running` (what /running lists), `pc.slots`, `pc.down`; `pc.paths` the requests."""
    pc = SimpleNamespace(running=[], slots=[], down=False, paths=[])

    def handler(req: httpx.Request) -> httpx.Response:
        pc.paths.append(req.url.path)
        if pc.down:
            raise httpx.ConnectError("refused")
        if req.url.path == "/running":
            return httpx.Response(200, json={"running": pc.running})
        if req.url.path == f"/upstream/{MODEL}/slots":
            return httpx.Response(200, json=pc.slots)
        raise AssertionError(f"the panel never asks {req.url.path}")

    monkeypatch.setattr(gateway, "client_factory", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    r = Redis.from_url(redis_url)
    await r.delete(BUSY_KEY)
    yield pc
    await r.delete(BUSY_KEY)
    await r.aclose()


async def _enable(env) -> None:
    async with env.sm() as s:
        (await s.get(Connector, "local_llm")).enabled = True
        await s.commit()


async def test_endpoint_idle_shape_for_a_viewer(env, no_pc):
    c = await _client(env)
    r = await c.get("/api/elaborazioni-gpu/adesso")
    assert r.status_code == 200, r.text
    b = r.json()
    assert set(b) == {"ora", "lavori", "prossimo", "modello", "stanotte", "ultima_ora", "ultime", "regista"}
    assert b["regista"]["attivo"] is True and b["regista"]["banco"] is None
    assert b["lavori"] == []
    assert b["modello"]["stato"] == "spento"
    assert (b["modello"]["occupato"], b["modello"]["richieste_in_corso"]) == (None, None)
    assert no_pc.paths == []  # model off: llama-swap is not asked
    assert b["prossimo"]["giro_at"] is None  # classification off
    assert b["prossimo"]["recupero_at"] is None  # backfill off
    assert b["prossimo"]["podcast"] is None or set(b["prossimo"]["podcast"]) >= {"edizione", "at"}
    st = b["stanotte"]
    assert st["finestra"] == "00:30–06:30" and st["acceso"] is False
    assert st["dalle"] < st["alle"]
    assert {"fatte", "da_fare", "totale", "classificate", "errori", "per_minuto", "fine_stimata", "in_corso",
            "avvisi_oggi", "ripasso"} <= set(st)
    assert st["ripasso"] == {"acceso": False, "da_fare": 0, "rilette": 0, "errori": 0}
    assert b["ultima_ora"] == {"classificate": 0, "errori": 0}
    assert b["ultime"] == []


async def test_endpoint_tells_running_work_model_and_tonight(env, no_pc):
    now = datetime.now(UTC)
    redis = Redis.from_url(env.redis_url)
    try:
        await redis.delete(ARCHIVE_KEY)  # the archive counts are cached a minute: none from an earlier test
        await adesso.inizia(redis, "giro", totale=12)
        await adesso.avanza(redis, "giro", fatti=5)
        await adesso.inizia(redis, "podcast", fase="voce", edizione="usa")
        async with env.sm() as s:
            (await s.get(Connector, "local_llm")).enabled = True
            s.add(AppSetting(key="newsllm.switches", value={"classificazione": True, "recupero": True}))
            await save_state(s, {"modello": {"raggiungibile": True, "caricato": False,
                                             "controllato_at": now.isoformat()},
                                 "last_round_at": (now - timedelta(minutes=5)).isoformat(),
                                 "ultima_risposta": now.isoformat()})
            v = await current_version(s)
            for i, (grave, esito) in enumerate(((True, "ok"), (False, "ok"), (False, "errore"))):
                n = NewsRow(link_key=f"a{i}", title_key=f"a{i}", title=f"Notizia {i}", provider="yahoo",
                            published_at=now - timedelta(minutes=i), first_seen_at=now - timedelta(days=3),
                            link=f"https://example.test/{i}")
                s.add(n)
                await s.flush()
                s.add(NewsClassification(news_id=n.id, version=v, model="m", esito=esito,
                                         simbolo="TSLA" if i == 0 else None, grave_regola=grave,
                                         seconds=2 if esito == "ok" else None,
                                         classified_at=now - timedelta(minutes=10 - i)))
            n = NewsRow(link_key="b", title_key="b", title="Da leggere", provider="yahoo",
                        published_at=now - timedelta(days=4), first_seen_at=now - timedelta(days=4))
            s.add(n)
            await s.commit()
        b = (await (await _client(env)).get("/api/elaborazioni-gpu/adesso")).json()
    finally:
        for lavoro in adesso.LAVORI:
            await adesso.finisci(redis, lavoro)
        await redis.aclose()
    by = {x["lavoro"]: x for x in b["lavori"]}
    assert (by["giro"]["fatti"], by["giro"]["totale"]) == (5, 12)
    assert (by["podcast"]["fase"], by["podcast"]["edizione"]) == ("voce", "usa")
    assert b["modello"]["stato"] == "dormiente" and b["modello"]["secondi_medi"] == 2.0
    assert (b["modello"]["occupato"], b["modello"]["richieste_in_corso"]) == (False, 0)
    assert no_pc.paths == ["/running"]  # not loaded: never the slots (that would load the model)
    giro_at = datetime.fromisoformat(b["prossimo"]["giro_at"])
    assert timedelta(minutes=9) < giro_at - now <= timedelta(minutes=10, seconds=5)
    assert b["prossimo"]["recupero_at"] is not None or b["stanotte"]["in_corso"]
    assert b["ultima_ora"] == {"classificate": 2, "errori": 1}
    assert [x["titolo"] for x in b["ultime"]] == ["Notizia 2", "Notizia 1", "Notizia 0"]
    assert b["ultime"][2]["grave"] is True and b["ultime"][2]["simbolo"] == "TSLA"
    assert b["ultime"][0]["esito"] == "errore"
    st = b["stanotte"]
    assert st["acceso"] is True and (st["fatte"], st["da_fare"], st["totale"]) == (3, 1, 4)


async def test_unreachable_model(env, no_pc):
    async with env.sm() as s:
        (await s.get(Connector, "local_llm")).enabled = True
        await save_state(s, {"modello": {"raggiungibile": False, "caricato": None},
                             "unreachable_since": "2026-12-09T20:00:00+00:00"})
        await s.commit()
    b = (await (await _client(env)).get("/api/elaborazioni-gpu/adesso")).json()
    assert b["modello"]["stato"] == "irraggiungibile"
    assert b["modello"]["irraggiungibile_da"] == "2026-12-09T20:00:00+00:00"


async def test_model_loading_is_not_asked_for_slots(env, no_pc):
    await _enable(env)
    no_pc.running = [{"model": MODEL, "state": "starting"}]
    b = (await (await _client(env)).get("/api/elaborazioni-gpu/adesso")).json()
    assert no_pc.paths == ["/running"]
    assert (b["modello"]["occupato"], b["modello"]["richieste_in_corso"]) == (False, 0)


async def test_model_busy_outside_the_planned_work(env, no_pc):
    await _enable(env)
    no_pc.running = [{"model": MODEL, "state": "ready"}]
    no_pc.slots = [{"id": 0, "is_processing": True}, {"id": 1, "is_processing": False},
                   {"id": 2, "is_processing": True}]
    c = await _client(env)
    b = (await c.get("/api/elaborazioni-gpu/adesso")).json()
    assert b["lavori"] == []
    assert (b["modello"]["occupato"], b["modello"]["richieste_in_corso"]) == (True, 2)
    assert no_pc.paths == ["/running", f"/upstream/{MODEL}/slots"]
    b = (await c.get("/api/elaborazioni-gpu/adesso")).json()  # cached a few seconds: many tabs, one question
    assert b["modello"]["occupato"] is True and len(no_pc.paths) == 2


async def test_model_ready_and_idle(env, no_pc):
    await _enable(env)
    no_pc.running = [{"model": MODEL, "state": "ready"}]
    no_pc.slots = [{"id": 0, "is_processing": False}]
    b = (await (await _client(env)).get("/api/elaborazioni-gpu/adesso")).json()
    assert (b["modello"]["occupato"], b["modello"]["richieste_in_corso"]) == (False, 0)


async def test_busy_unknown_when_the_pc_does_not_answer(env, no_pc):
    await _enable(env)
    no_pc.down = True
    r = await (await _client(env)).get("/api/elaborazioni-gpu/adesso")
    assert r.status_code == 200
    assert (r.json()["modello"]["occupato"], r.json()["modello"]["richieste_in_corso"]) == (None, None)


def test_estimates():
    start = datetime(2026, 12, 10, 1, 0, tzinfo=UTC)
    end = datetime(2026, 12, 10, 5, 30, tzinfo=UTC)
    assert stima_fine(0, 15, start, end) == {"fine_stimata": None, "notti": 0}
    assert stima_fine(150, 15, start, end) == {"fine_stimata": (start + timedelta(minutes=10)).isoformat(),
                                                "notti": 1}
    assert stima_fine(15 * 1000, 15, start, end)["notti"] == 4  # 1000 min: 270 tonight, 360 + 360 + 10
    assert stima_fine(10, 0, start, end) == {"fine_stimata": None, "notti": None}



async def test_endpoint_shows_the_regista_holder_queue_and_switches(env, no_pc):
    """The «Regista» panel: the bench holding the card, the requests running and waiting by job, the last switches
    and today's count (newsllm.regista)."""
    import asyncio
    import contextlib

    from smtrading.newsllm import regista

    redis = Redis.from_url(env.redis_url)
    try:
        await redis.delete(regista.BIGLIETTI, regista.SCHEDA, regista.CAMBI, regista.BANCO_KEY)
        await regista._registra_cambio(redis, regista._clock(), {"da": "a", "a": "b", "perche": "attesa massima",
                                                                 "lavoro": "documenti"})
        inside, release = asyncio.Event(), asyncio.Event()

        async def job():
            async with regista.turno(redis, "riassunti", MODEL):
                inside.set()
                await release.wait()

        t = asyncio.create_task(job())
        await inside.wait()
        b = (await (await _client(env)).get("/api/elaborazioni-gpu/adesso")).json()["regista"]
        release.set()
        await t
        assert b["attivo"] is True and b["modello"] == MODEL
        assert [(x["lavoro"], x["etichetta"], x["modello"]) for x in b["in_corso"]] == [
            ("riassunti", "riassunti per gli agenti", MODEL)]
        assert b["cambi"][0]["perche"] == "attesa massima" and b["cambi_oggi"] >= 1
        async with regista.banco_esclusivo(redis, "modelli-valuta"):
            b = (await (await _client(env)).get("/api/elaborazioni-gpu/adesso")).json()["regista"]
        assert b["banco"]["chi"] == "modelli-valuta"
    finally:
        with contextlib.suppress(Exception):
            await redis.delete(regista.BIGLIETTI, regista.SCHEDA, regista.CAMBI, regista.BANCO_KEY)
        await redis.aclose()
