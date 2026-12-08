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
from smtrading.newsllm.models import NewsClassification
from smtrading.newsllm.settings import current_version
from smtrading.storico.dati_models import NewsRow

NOW = datetime(2026, 12, 8, 21, 0, tzinfo=UTC)


def answer(simbolo="TSLA", tipo="giudizio_analisti", direzione="negativa", grave=False, imp=3) -> str:
    return json.dumps({"motivo": "Downgrade", "simbolo": simbolo, "tipo": tipo, "direzione": direzione,
                       "grave_negativa": grave, "importanza": imp})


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
    probe = {"down": False, "running": []}

    def handler(req: httpx.Request) -> httpx.Response:
        if probe["down"]:
            raise httpx.ConnectError("refused")
        if req.url.path == "/running":
            return httpx.Response(200, json={"running": probe["running"]})
        calls.append(json.loads(req.content))
        r = replies.pop(0) if replies else answer()
        if isinstance(r, Exception):
            raise r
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


async def test_bad_answer_is_an_error_row(env):
    await env.news("Tesla news", NOW - timedelta(hours=1))
    env.replies.append("non json")
    res = await classify.classify_batch(env.sm, env.redis, recent=True, now=NOW, limit=10)
    assert (res.classified, res.errors, res.unreachable) == (0, 1, False)
    [r] = await rows(env.sm)
    assert r.esito == "errore" and r.errore and r.tipo is None
    again = await classify.classify_batch(env.sm, env.redis, recent=True, now=NOW, limit=10)
    assert again.classified == again.errors == 0 and len(env.calls) == 1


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
