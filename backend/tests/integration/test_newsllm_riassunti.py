"""Uso 4, «Riassunti per gli agenti» (spec 2026-12-11-riassunti-agenti): the worker job that digests, per symbol held,
the news (and events, and market context) for the agents. Off by default, no model by default (then nothing, and the
state says so), every number and ticker verified against the inputs (a digest that fails is dropped)."""

import json
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D

import httpx
import pytest
from redis.asyncio import Redis
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.brokers.models import BrokerLink
from smtrading.common.db import make_engine
from smtrading.connectors.models import Connector
from smtrading.datasources import gateway
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.newsllm import riassunti, settings
from smtrading.newsllm.models import NewsClassification
from smtrading.portfolios.models import Portfolio
from smtrading.positions.models import Position
from smtrading.storico.dati_models import CalendarEventRow, NewsRow

NOW = datetime(2026, 12, 11, 7, 0, tzinfo=UTC)  # 08:00 in Rome: the daily digest is due, the intraday one not yet
MODEL = "qwen3-14b"


def good(testo="Eni porta il riacquisto a 1.500 milioni.", tono="misto",
         fonti=("n1",)) -> str:
    return json.dumps({"testo": testo, "punti": [{"fatto": "Riacquisto portato a 1500 milioni", "fonti": list(fonti)}],
                       "tono": tono})


@pytest.fixture
async def env(fresh_db, redis_url, monkeypatch):
    for k, v in (("DATABASE_URL", fresh_db), ("REDIS_URL", redis_url), ("MASTER_KEY", "test-master-key"),
                 ("ADMIN_EMAIL", "admin@example.com"), ("ADMIN_PASSWORD", "test-password")):
        monkeypatch.setenv(f"SMT_{k}", v)
    engine = make_engine(fresh_db)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    redis = Redis.from_url(redis_url)
    await redis.flushdb()
    calls: list[dict] = []
    replies: list = []
    probe = {"down": False}

    def handler(req: httpx.Request) -> httpx.Response:
        if probe["down"]:
            raise httpx.ConnectError("refused")
        if req.url.path == "/running":
            return httpx.Response(200, json={"running": []})
        calls.append(json.loads(req.content))
        r = replies.pop(0) if replies else good()
        return httpx.Response(200, json={"choices": [{"message": {"content": r}}]})

    monkeypatch.setattr(gateway, "client_factory",
                        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    async with sm() as s:
        s.add(Instrument(symbol="ENI.MI", name="Eni S.p.A.", asset_class=AssetClass.eu_equity, market="MIL", currency="EUR"))
        link = BrokerLink(name=f"L-{uuid.uuid4().hex[:8]}", kind="alpaca_paper")
        s.add(link)
        await s.flush()
        p = Portfolio(name=f"P-{uuid.uuid4().hex[:6]}", code="PRV", broker_link_id=link.id)
        s.add(p)
        await s.flush()
        s.add(Position(portfolio_id=p.id, symbol="ENI.MI", qty=D(100), avg_price=D(13)))
        await s.commit()

    class Env:
        pass

    e = Env()
    e.sm, e.redis, e.calls, e.replies, e.probe = sm, redis, calls, replies, probe

    async def turn_on(model: str | None = MODEL) -> None:
        async with sm() as s:
            await settings.save_switches(s, {"modello": True, "riassunti": True})
            if model:
                await settings.save_models(s, {"riassunti": model})
            await s.commit()

    async def news(title, published, *, tags=("ENI.MI",), grave=False, direzione="positiva") -> int:
        async with sm() as s:
            row = NewsRow(link_key=f"lk-{title}", title_key=f"tk-{title}", title=title, provider="yahoo",
                          source="Reuters", published_at=published, first_seen_at=published, symbols=list(tags),
                          link=f"https://example.test/{abs(hash(title))}")
            s.add(row)
            await s.flush()
            s.add(NewsClassification(news_id=row.id, version=await settings.current_version(s), model="m",
                                     esito="ok", simbolo_modello="ENI.MI", simbolo="ENI.MI", tipo="altro",
                                     direzione=direzione, importanza=2, grave_modello=grave, grave_regola=False,
                                     motivo="motivo", corrente=True))  # the current reading (main's 0079)
            await s.commit()
            return row.id

    async def bars(*closes) -> None:
        async with sm() as s:
            for i, c in enumerate(closes):
                day = date(2026, 12, 10) - timedelta(days=i)
                await s.execute(text(
                    "INSERT INTO bars_1d (symbol, day, ts, open, high, low, close, volume, provider) "
                    "VALUES ('ENI.MI', :d, :ts, :c, :c, :c, :c, 1000, 'yahoo')"),
                    {"d": day, "ts": datetime.combine(day, datetime.min.time(), tzinfo=UTC), "c": D(c)})
            await s.commit()

    e.turn_on, e.news, e.bars = turn_on, news, bars
    e.job = lambda now=NOW: riassunti.RiassuntiJob(sm, redis, clock=lambda: now)
    yield e
    await redis.flushdb()
    await redis.aclose()
    await engine.dispose()


async def state(sm) -> dict:
    async with sm() as s:
        return await riassunti.load_state(s)


async def test_off_by_default_does_nothing(env):
    await env.news("Eni raises buyback to 1,500 million euros", NOW - timedelta(hours=2))
    await env.job().tick()
    assert env.calls == [] and await env.redis.keys("riassunti:*") == []
    assert (await state(env.sm))["stato"] == "spento"


async def test_no_model_chosen_does_nothing_and_says_so(env):
    await env.turn_on(model=None)
    await env.news("Eni raises buyback to 1,500 million euros", NOW - timedelta(hours=2))
    await env.job().tick()
    assert env.calls == [] and await env.redis.keys("riassunti:giorno:*") == []
    st = await state(env.sm)
    assert st["stato"] == "senza_modello" and "nessun modello" in st["motivo"]


async def test_daily_digest_stored_with_code_parts_and_size(env):
    await env.turn_on()
    await env.bars("14.235", "13.9")
    nid = await env.news("Eni raises buyback to 1,500 million euros", NOW - timedelta(hours=2))
    gid = await env.news("CONSOB asks Eni for documents", NOW - timedelta(hours=3), grave=True,
                         direzione="negativa")
    async with env.sm() as s:
        s.add(CalendarEventRow(event_key="ev1", source="yahoo", kind="earnings", symbol="ENI.MI",
                               title="Eni Q4 results", event_date=date(2026, 12, 15)))
        await s.commit()
    env.replies.append(good(testo="Eni porta il riacquisto a 1.500 milioni (n1); CONSOB chiede documenti (n2). "
                                  "Chiusura a 14,235. Risultati il 15/12 (e1).", fonti=("n1", "n2")))
    await env.job().tick()
    assert len(env.calls) == 1 and env.calls[0]["model"] == MODEL
    prompt = env.calls[0]["messages"][-1]["content"]
    assert "Eni raises buyback" in prompt and "14.235" in prompt and "Eni Q4 results" in prompt
    d = (await riassunti.read(env.redis, "giorno", ["ENI.MI"]))["ENI.MI"]
    assert d["simbolo"] == "ENI.MI" and d["finestra"] == "giorno" and d["modello"] == MODEL
    assert d["tono"] == "misto" and d["punti"][0]["fonti"] == [f"n:{nid}", f"n:{gid}"]
    assert [g["id"] for g in d["gravi"]] == [gid] and d["gravi"][0]["link"].startswith("https://example.test/")
    assert d["conteggi"] == {"notizie": 2, "gravi": 1, "positive": 1, "negative": 1}
    assert d["mercato"]["chiusura"] == "14.235" and d["mercato"]["precedente"] == "13.9"
    assert d["eventi"][0]["titolo"] == "Eni Q4 results"
    m = d["misura"]
    assert m["caratteri_prima"] > 0 and m["caratteri_dopo"] > 0
    assert m["token_stimati_prima"] == -(-m["caratteri_prima"] // 4)
    st = await state(env.sm)
    assert st["stato"] == "attivo" and st["oggi"]["fatti"] == 1 and st["oggi"]["caratteri_prima"] == m[
        "caratteri_prima"]
    # done for today: the next tick asks nothing
    await env.job(NOW + timedelta(minutes=5)).tick()
    assert len(env.calls) == 1


async def test_invented_number_drops_the_digest_and_is_not_retried(env):
    await env.turn_on()
    await env.news("Eni raises buyback to 1,500 million euros", NOW - timedelta(hours=2))
    await riassunti.store(env.redis, {"simbolo": "ENI.MI", "finestra": "giorno", "data": "2026-12-10",
                                      "impronta": "vecchia", "generato_at": (NOW - timedelta(days=1)).isoformat()})
    env.replies.append(good(testo="Eni sale del 7,3% dopo il riacquisto."))
    await env.job().tick()
    assert len(env.calls) == 1
    assert await riassunti.read(env.redis, "giorno", ["ENI.MI"]) == {}  # the old one is gone too
    st = await state(env.sm)
    assert st["oggi"]["scartati"] == 1 and "7,3" in st["ultimi_scarti"][0]["motivo"]
    await env.job(NOW + timedelta(minutes=1)).tick()
    assert len(env.calls) == 1  # same inputs: not asked again


async def test_no_news_digest_from_code_without_the_model(env):
    await env.turn_on()
    await env.bars("14.235", "13.9")
    await env.job().tick()
    assert env.calls == []
    d = (await riassunti.read(env.redis, "giorno", ["ENI.MI"]))["ENI.MI"]
    assert d["modello"] is None and "Nessuna notizia" in d["testo"] and d["conteggi"]["notizie"] == 0


async def test_intraday_rebuilt_at_most_hourly_and_only_on_new_inputs(env):
    await env.turn_on()
    t0 = datetime(2026, 12, 11, 9, 0, tzinfo=UTC)  # 10:00 in Rome
    await env.news("Eni raises buyback to 1,500 million euros", t0 - timedelta(hours=1))
    await env.job(t0).tick()  # the daily one and the intraday one
    assert len(env.calls) == 2
    assert set(await riassunti.read(env.redis, "intraday", ["ENI.MI"])) == {"ENI.MI"}
    await env.news("Eni signs a gas deal", t0 + timedelta(minutes=10))
    await env.job(t0 + timedelta(minutes=30)).tick()
    assert len(env.calls) == 2  # new news, but less than an hour since the last one
    await env.job(t0 + timedelta(minutes=70)).tick()
    assert len(env.calls) == 3
    await env.job(t0 + timedelta(minutes=140)).tick()
    assert len(env.calls) == 3  # nothing new


async def test_model_down_stops_quietly(env):
    await env.turn_on()
    await env.news("Eni raises buyback to 1,500 million euros", NOW - timedelta(hours=2))
    env.probe["down"] = True
    await env.job().tick()
    assert await riassunti.read(env.redis, "giorno", ["ENI.MI"]) == {}
    st = await state(env.sm)
    assert st["ultimo_giro"]["errore"]
    env.probe["down"] = False
    await env.job(NOW + timedelta(minutes=1)).tick()
    assert set(await riassunti.read(env.redis, "giorno", ["ENI.MI"])) == {"ENI.MI"}


async def test_served_counts(env):
    await riassunti.count_served(env.redis, NOW, [{"misura": {"caratteri_prima": 1000, "caratteri_dopo": 200}},
                                                  {"misura": {"caratteri_prima": 500, "caratteri_dopo": 100}}])
    out = await riassunti.served(env.redis, NOW, days=2)
    assert out[0] == {"giorno": "2026-12-11", "chiamate": 1, "riassunti": 2, "caratteri_prima": 1500,
                      "caratteri_dopo": 300, "risparmio_pct": 80.0}
    assert out[1]["chiamate"] == 0


async def test_connector_off_switch(env):
    async with env.sm() as s:
        await settings.save_switches(s, {"riassunti": True})
        await settings.save_models(s, {"riassunti": MODEL})
        assert (await s.get(Connector, "local_llm")).enabled is False
        await s.commit()
    await env.job().tick()
    assert env.calls == [] and (await state(env.sm))["stato"] == "spento"


async def test_universe_held_then_open_proposals_then_watchlists(env):
    """Owner decision (11/12): the digests also cover the open proposals' symbols and the agents' watchlists, held
    first, then proposals, then watchlists, capped; a proposal answered (approval or veto with its ref), closed by an
    outcome, or too old does not count; an archived portfolio's proposal neither."""
    from smtrading.activity.models import Decision
    from smtrading.agents import service as agents
    from smtrading.watch.models import Watchlist, WatchlistItem

    async with env.sm() as s:
        agent, _ = await agents.create_agent(s, "pm-test")
        pid = (await s.scalars(select(Portfolio.id))).first()
        wl = Watchlist(agent_id=agent.id, name="osservati")
        s.add(wl)
        await s.flush()
        for sym in ("AAA.MI", "ENI.MI", "ZZZ"):
            s.add(WatchlistItem(watchlist_id=wl.id, symbol=sym))

        def dec(kind, symbols, ref, **kw):
            s.add(Decision(agent_id=agent.id, portfolio_id=pid, kind=kind, summary="x", symbols=symbols,
                           details={"ref": ref}, **kw))

        dec("proposal", ["UCG.MI"], "PROP-1")  # open
        dec("proposal", ["ISP.MI"], "PROP-2")  # approved below
        dec("approval", ["ISP.MI"], "PROP-2", outcome="approvata")
        dec("proposal", ["STLAM.MI"], "PROP-3", outcome="respinta")  # closed by its outcome
        await s.flush()
        old = Decision(agent_id=agent.id, portfolio_id=pid, kind="proposal", summary="x", symbols=["OLD.MI"],
                       details={"ref": "PROP-4"})
        s.add(old)
        await s.flush()
        old.created_at = NOW - timedelta(days=10)
        await s.commit()
        aid = agent.id
    async with env.sm() as s:
        assert await riassunti.universe(s, now=NOW) == ["ENI.MI", "UCG.MI", "AAA.MI", "ZZZ"]
        assert await riassunti.universe(s, now=NOW, limit=2) == ["ENI.MI", "UCG.MI"]
        # one agent's set: its portfolios (none assigned: no held, no proposals) and its watchlists
        assert await riassunti.universe(s, now=NOW, agent_id=aid) == ["AAA.MI", "ENI.MI", "ZZZ"]
