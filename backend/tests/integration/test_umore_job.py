"""«Umore dei social» (uso 9), the worker job: nothing with its switch off, without a model chosen for the job (never
another job's model), with the local model off or with no social source on; a round collects the posts of the titles
that matter (deduplicated, only fingerprint and excerpt), the local model reads them (stops at the first failure),
the Telegram signal goes out only with `umore_avviso`, only for a title held on a real-money portfolio, once a day;
old posts are deleted. get_social_mood reads it back."""

import json
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import httpx
import pytest
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.brokers.models import BrokerLink
from smtrading.common.db import make_engine
from smtrading.connectors.models import Connector
from smtrading.connectors.service import update_connector
from smtrading.datasources import gateway
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.newsllm import adesso, settings
from smtrading.portfolios.models import Portfolio
from smtrading.positions.models import Position
from smtrading.telegram.models import TelegramOutbox
from smtrading.umore import aggregate, servizio, testo
from smtrading.umore import job as umore_job
from smtrading.umore.models import SocialPost

NOW = datetime(2026, 12, 11, 14, 0, tzinfo=UTC)
MODEL = "qwen3-14b"


def answer(tono=1, argomento="prezzo_tecnico", voce=False, spam=False) -> str:
    return json.dumps({"tono": tono, "argomento": argomento, "voce": voce, "spam": spam})


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture
async def env(fresh_db, redis_url, monkeypatch):
    for k, v in (("DATABASE_URL", fresh_db), ("REDIS_URL", redis_url), ("MASTER_KEY", "test-master-key"),
                 ("ADMIN_EMAIL", "admin@example.com"), ("ADMIN_PASSWORD", "test-password")):
        monkeypatch.setenv(f"SMT_{k}", v)
    engine = make_engine(fresh_db)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    redis = Redis.from_url(redis_url)
    await redis.flushdb()
    llm_calls: list[dict] = []
    replies: list = []
    social: dict = {"posts": {}, "calls": [], "down": False}
    probe = {"down": False}

    def handler(req: httpx.Request) -> httpx.Response:
        host = req.url.host
        if host == "bsky.social":
            social["calls"].append(req)
            if social["down"]:
                return httpx.Response(503)
            if req.url.path.endswith("createSession"):
                return httpx.Response(200, json={"accessJwt": "tok"})
            q = req.url.params["q"]
            return httpx.Response(200, json={"posts": [
                {"uri": uri, "record": {"text": text, "createdAt": at.isoformat()}, "labels": [],
                 "author": {"handle": "someone.bsky.social"}}
                for uri, text, at in social["posts"].get(q, [])]})
        if probe["down"]:
            raise httpx.ConnectError("refused")
        if req.url.path == "/running":
            return httpx.Response(200, json={"running": []})
        if req.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": MODEL}]})
        llm_calls.append(json.loads(req.content))
        r = replies.pop(0) if replies else answer()
        if isinstance(r, Exception):
            raise r
        return httpx.Response(200, json={"choices": [{"message": {"content": r}}]})

    monkeypatch.setattr(gateway, "client_factory",
                        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    async with sm() as s:
        (await s.get(Connector, "local_llm")).enabled = True
        await update_connector(s, "social_bluesky", enabled=True,
                               config={"handle": "acct.bsky.social", "app_password": "pw"})
        for sym, name, ac in (("TSLA", "Tesla, Inc.", AssetClass.us_equity),
                              ("AAPL", "Apple Inc.", AssetClass.us_equity)):
            s.add(Instrument(symbol=sym, name=name, asset_class=ac, market="NASDAQ", currency="USD"))
        await s.flush()
        for sym, kind in (("TSLA", "alpaca_live"), ("AAPL", "alpaca_paper")):
            link = BrokerLink(name=f"L-{uuid.uuid4().hex[:8]}", kind=kind)
            s.add(link)
            await s.flush()
            p = Portfolio(name=f"P-{uuid.uuid4().hex[:6]}", code="REA" if kind == "alpaca_live" else "SIM",
                          broker_link_id=link.id)
            s.add(p)
            await s.flush()
            s.add(Position(portfolio_id=p.id, symbol=sym, qty=D(10), avg_price=D(100)))
        await settings.save_switches(s, {"umore": True})
        await settings.save_models(s, {"umore": MODEL})
        await s.commit()

    class Env:
        pass

    e = Env()
    e.sm, e.redis, e.llm_calls, e.replies, e.social, e.probe = sm, redis, llm_calls, replies, social, probe

    def posts(term, n, *, start=0, at=NOW - timedelta(minutes=30)):
        social["posts"].setdefault(term, []).extend(
            (f"at://did:plc:x/app.bsky.feed.post/{term}{i}", f"@tizio {term} post {i} https://x.test", at)
            for i in range(start, start + n))

    e.add_posts = posts
    yield e
    await redis.aclose()
    await engine.dispose()


def job(env, t=NOW) -> umore_job.UmoreJob:
    return umore_job.UmoreJob(env.sm, env.redis, clock=Clock(t))


async def rows(env) -> list[SocialPost]:
    async with env.sm() as s:
        return list((await s.scalars(select(SocialPost).order_by(SocialPost.id))).all())


async def state(env) -> dict:
    async with env.sm() as s:
        return await umore_job.load_state(s)


async def outbox(env) -> list[TelegramOutbox]:
    async with env.sm() as s:
        return list((await s.scalars(select(TelegramOutbox))).all())


async def set_switches(env, **sw):
    async with env.sm() as s:
        await settings.save_switches(s, sw)
        await s.commit()


async def test_switch_off_does_nothing(env):
    env.add_posts("$TSLA", 2)
    await set_switches(env, umore=False)
    assert await job(env).tick() is None
    assert env.social["calls"] == [] and env.llm_calls == [] and await rows(env) == []
    assert (await state(env))["fermo"] == "spento"


async def test_no_model_chosen_does_nothing_and_says_so(env):
    env.add_posts("$TSLA", 2)
    async with env.sm() as s:
        await settings.save_models(s, {"umore": None})
        await s.commit()
        models = await settings.load_models(s)
    assert models["umore"] is None and models["classificazione"] == "qwen3-4b-instruct-2507"
    assert await job(env).tick() is None
    assert env.social["calls"] == [] and env.llm_calls == []
    assert (await state(env))["fermo"] == "nessun modello scelto"


async def test_master_off_or_no_source_does_nothing(env):
    async with env.sm() as s:
        await settings.save_switches(s, {"modello": False})
        await s.commit()
    assert await job(env).tick() is None
    assert (await state(env))["fermo"] == "modello locale spento"
    async with env.sm() as s:
        await settings.save_switches(s, {"modello": True})
        await update_connector(s, "social_bluesky", enabled=False)
        await s.commit()
    assert await job(env).tick() is None
    assert (await state(env))["fermo"] == "nessuna fonte accesa" and env.social["calls"] == []


async def test_round_collects_dedups_scores_and_keeps_no_author(env):
    env.add_posts("$TSLA", 3)
    env.add_posts("$AAPL", 1)
    env.replies.extend([answer(tono=-2, voce=True), answer(), answer(spam=True), answer(tono=2)])
    out = await job(env).tick()
    assert out == {"raccolti": 4, "letti": 4}
    got = await rows(env)
    assert {r.simbolo for r in got} == {"TSLA", "AAPL"} and all(r.esito == "ok" for r in got)
    assert all("@" not in r.estratto and "http" not in r.estratto and "tizio" not in r.estratto for r in got)
    assert all(r.impronta == testo.fingerprint("social_bluesky", f"at://did:plc:x/app.bsky.feed.post/"
                                                                   f"${r.simbolo}{r.estratto.split()[-1]}")
               for r in got)
    assert all(r.modello == MODEL and r.versione for r in got)
    assert {c["model"] for c in env.llm_calls} == {MODEL}
    st = await state(env)
    assert st["fermo"] is None and st["ultimo_giro"]["raccolti"] == 4 and st["ultimo_giro"]["letti"] == 4
    # within the hour: no new round, the same posts are never stored twice
    env.add_posts("$TSLA", 1, start=3)
    assert await job(env, NOW + timedelta(minutes=10)).tick() == {"raccolti": 0, "letti": 0}
    assert await job(env, NOW + timedelta(minutes=60)).tick() == {"raccolti": 1, "letti": 1}
    assert len(await rows(env)) == 5


async def test_reading_stops_at_first_failure_and_resumes(env):
    env.add_posts("$TSLA", 3)
    env.replies.extend([answer(), httpx.ConnectError("refused")])
    out = await job(env).tick()
    assert out == {"raccolti": 3, "letti": 1}
    assert len(env.llm_calls) == 2
    st = await state(env)
    assert "non risponde" in st["ultimo_errore"]
    out = await job(env, NOW + timedelta(minutes=1)).tick()  # the rest at the next tick, no new round
    assert out == {"raccolti": 0, "letti": 2}
    assert all(r.esito == "ok" for r in await rows(env))


async def test_bad_answer_is_an_error_row(env):
    env.add_posts("$TSLA", 1)
    env.replies.append('{"tono": 7}')
    await job(env).tick()
    (r,) = await rows(env)
    assert r.esito == "errore" and r.tono is None and "risposta non valida" in r.errore


async def test_source_down_is_reported_and_others_go_on(env):
    env.social["down"] = True
    out = await job(env).tick()
    assert out == {"raccolti": 0, "letti": 0}
    assert "Bluesky" in (await state(env))["ultimo_giro"]["errori_fonti"]["social_bluesky"]


async def _history(env, symbol, per_day=1, days=30):
    async with env.sm() as s:
        for d in range(1, days + 1):
            for i in range(per_day):
                s.add(SocialPost(fonte="social_bluesky", simbolo=symbol, impronta=f"h{symbol}{d}-{i}",
                                 estratto="x", postato_at=NOW - timedelta(days=d),
                                 letto_at=NOW - timedelta(days=d), esito="ok", tono=1,
                                 argomento="altro", voce=False, spam=False))
        await s.commit()


async def test_spike_alert_only_with_switch_only_real_holdings_once_a_day(env):
    await _history(env, "TSLA")
    await _history(env, "AAPL")
    env.add_posts("$TSLA", 12)
    env.add_posts("$AAPL", 12)
    await job(env).tick()
    assert await outbox(env) == []  # umore_avviso off: nothing to the owner
    await set_switches(env, umore_avviso=True)
    await job(env, NOW + timedelta(minutes=1)).tick()
    (msg,) = await outbox(env)  # AAPL is held only on a simulated portfolio: no message
    assert "TSLA" in msg.text and "picco di menzioni" in msg.text and "non un ordine" in msg.text.lower()
    assert msg.category == "event" and msg.source == "system:gpu"
    env.add_posts("$TSLA", 5, start=12)
    await job(env, NOW + timedelta(minutes=61)).tick()
    assert len(await outbox(env)) == 1  # once a day per title


async def test_first_day_of_collection_is_no_spike(env):
    """Collection starts today: every title's «30-day average» would be 0, so any busy title would «spike». No alert
    until the title has been observed MIN_BASELINE_DAYS; the first search day is kept per title in the state."""
    await set_switches(env, umore_avviso=True)
    env.add_posts("$TSLA", 15)
    await job(env).tick()
    assert await outbox(env) == []
    st = await state(env)
    assert st["prima_ricerca"]["TSLA"] == "2026-12-11" and st["prima_ricerca"]["AAPL"] == "2026-12-11"
    async with env.sm() as s:
        assert await servizio.observed_since(s, "TSLA") == NOW.date()
        m = await servizio.mood(s, "TSLA", days=1, now=NOW)
    (today,) = m["giorni"]
    assert today["menzioni"] == 15 and today["storico_sufficiente"] is False and today["media_30g"] is None
    assert today["segnali"] == [] and "storico insufficiente" in m["nota"]
    # a week later the same title (still searched every round, quiet) spikes for real
    later = NOW + timedelta(days=aggregate.MIN_BASELINE_DAYS)
    env.add_posts("$TSLA", 12, start=100, at=later - timedelta(minutes=5))
    await job(env, later).tick()
    (msg,) = await outbox(env)
    assert "TSLA" in msg.text and "picco di menzioni" in msg.text and "media 30 giorni 2,14" in msg.text
    assert (await state(env))["prima_ricerca"]["TSLA"] == "2026-12-11"  # the first search, never moved


async def test_title_searched_long_ago_without_posts_has_a_baseline(env):
    """The first search is what counts, not the first post: a title searched for weeks with no post at all has a
    real baseline of 0, and its first busy day is a spike."""
    async with env.sm() as s:
        await umore_job.save_state(s, {"prima_ricerca": {"TSLA": "2026-11-20"}})
        await s.commit()
    await set_switches(env, umore_avviso=True)
    env.add_posts("$TSLA", 12)
    await job(env).tick()
    (msg,) = await outbox(env)
    assert "picco di menzioni" in msg.text and "media 30 giorni 0,00" in msg.text
    async with env.sm() as s:
        assert await servizio.observed_since(s, "TSLA") == NOW.date() - timedelta(days=21)
        assert await servizio.observed_since(s, "NVDA") is None


async def test_old_posts_deleted(env):
    async with env.sm() as s:
        s.add(SocialPost(fonte="social_bluesky", simbolo="TSLA", impronta="old", estratto="x",
                         postato_at=NOW - timedelta(days=umore_job.KEEP_DAYS + 1), esito="ok", tono=0,
                         argomento="altro", voce=False, spam=False))
        await s.commit()
    await job(env).tick()
    assert "old" not in {r.impronta for r in await rows(env)}


async def test_mood_reads_back(env):
    await _history(env, "TSLA", per_day=2)
    env.add_posts("$TSLA", 12)
    env.replies.extend([answer(tono=-1)] * 12)
    await job(env).tick()
    async with env.sm() as s:
        m = await servizio.mood(s, "tsla", days=2, now=NOW)
    assert m["symbol"] == "TSLA" and [g["giorno"] for g in m["giorni"]] == ["2026-12-10", "2026-12-11"]
    today = m["giorni"][-1]
    assert today["menzioni"] == 12 and today["tono_medio"] == "-1.00" and today["media_30g"] == "2.00"
    assert today["segnali"] == ["picco_menzioni", "tono_crollato"]
    assert len(m["ultimi_post"]) == 10 and set(m["ultimi_post"][0]) == {
        "fonte", "ora", "estratto", "tono", "argomento", "voce"}
    assert m["fonti_accese"] == ["social_bluesky"] and m["nota"]


async def test_adesso_shows_the_reading(env, monkeypatch):
    seen = []
    real = adesso.avanza

    async def spy(redis, lavoro, **kw):
        seen.append(lavoro)
        await real(redis, lavoro, **kw)

    monkeypatch.setattr(adesso, "avanza", spy)
    env.add_posts("$TSLA", 1)
    await job(env).tick()
    assert seen == ["umore"] and await adesso.leggi(env.redis) == []  # cleared at the end


async def test_symbols_real_holdings_first(env):
    async with env.sm() as s:
        syms = await servizio.symbols_that_matter(s)
        held = await servizio.real_held(s)
    assert syms[0] == "TSLA" and "AAPL" in syms and held == {"TSLA"}

