"""The «prima dei conti» job (use n. 7 of the 16 GB card): off by default and without a model by default (then nothing,
said in its status), the card of a title held on a real-money portfolio the evening before its report (facts from the
calendar, the news, the filings, the protective orders; the model's summary checked), retried while the model does
not answer, Telegram only behind its own switch and once; the MCP reader shows an agent only its portfolios."""

import json
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D

import httpx
import pytest
from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.agents.models import Agent, AgentPortfolio
from smtrading.brokers.models import BrokerLink
from smtrading.common.db import make_engine
from smtrading.common.errors import SMTError
from smtrading.connectors.models import Connector
from smtrading.datasources import gateway
from smtrading.engine.models import Order, OrderSide, OrderStatus, OrderType
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.marketdata.cache import write_quote
from smtrading.marketdata.types import CalendarEvent, Quote
from smtrading.newsllm import settings
from smtrading.newsllm.models import NewsClassification
from smtrading.portfolios.models import Portfolio
from smtrading.positions.models import Position
from smtrading.primadeiconti import job as pdc
from smtrading.storico.dati_models import CalendarEventRow, NewsRow
from smtrading.telegram.models import TelegramOutbox

# Thursday 10/12/2026 19:00 in Rome; AAPL reports on Friday 11/12 after the close
NOW = datetime(2026, 12, 10, 18, 0, tzinfo=UTC)
REPORT = date(2026, 12, 11)
MODEL = "qwen3-14b"


def reply(notizie="Le notizie parlano di un'indagine dell'UE.", rischi=("Lo stop è il 10% sotto il prezzo.",)):
    return json.dumps({"notizie": notizie, "documenti": "", "rischi": list(rischi)})


class FakeRouter:
    def __init__(self):
        self.calls = []
        self.fail = False

    async def get_calendar(self, symbols, start, end):
        self.calls.append((list(symbols), start, end))
        if self.fail:
            raise RuntimeError("provider down")
        return [CalendarEvent("AAPL", "earnings", REPORT, {"eps_estimate": "1.52", "revenue_estimate": "94500000000",
                                                           "hour": "amc"}),
                CalendarEvent("AAPL", "earnings", date(2026, 10, 30), {"eps_estimate": "1.60", "eps_actual": "1.64"}),
                CalendarEvent("AAPL", "dividend", REPORT, {"amount": "0.25"}),
                CalendarEvent("MSFT", "earnings", date(2027, 1, 28), {})]


@pytest.fixture
async def env(fresh_db, redis_url, monkeypatch):
    for k, v in (("DATABASE_URL", fresh_db), ("REDIS_URL", redis_url), ("MASTER_KEY", "test-master-key"),
                 ("ADMIN_EMAIL", "admin@example.com"), ("ADMIN_PASSWORD", "test-password")):
        monkeypatch.setenv(f"SMT_{k}", v)
    engine = make_engine(fresh_db)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    redis = Redis.from_url(redis_url)
    calls: list[dict] = []
    replies: list = []
    probe = {"down": False}

    def handler(req: httpx.Request) -> httpx.Response:  # the fake llama-swap
        if probe["down"]:
            raise httpx.ConnectError("refused")
        calls.append(json.loads(req.content))
        r = replies.pop(0) if replies else reply()
        return httpx.Response(200, json={"choices": [{"message": {"content": r}}]})

    monkeypatch.setattr(gateway, "client_factory", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    async with sm() as s:
        (await s.get(Connector, "local_llm")).enabled = True
        for sym in ("AAPL", "MSFT"):
            s.add(Instrument(symbol=sym, name=f"{sym} Inc.", asset_class=AssetClass.us_equity, market="NASDAQ",
                             currency="USD"))
        await s.flush()
        rea, rit = await portfolio(s, "REA"), await portfolio(s, "RIT")
        sim = await portfolio(s, "SIM", live=False)
        s.add(Position(portfolio_id=rea.id, symbol="AAPL", qty=D(10), avg_price=D(190)))
        s.add(Position(portfolio_id=sim.id, symbol="MSFT", qty=D(5), avg_price=D(400)))  # simulated: not a target
        s.add(Order(portfolio_id=rea.id, symbol="AAPL", side=OrderSide.sell, type=OrderType.stop, qty=D(10),
                    stop_price=D(180), status=OrderStatus.new, role="stop_loss", reduce_only=True))
        s.add(Order(portfolio_id=rea.id, symbol="AAPL", side=OrderSide.sell, type=OrderType.limit, qty=D(10),
                    limit_price=D(230), status=OrderStatus.new, role="take_profit", reduce_only=True))
        s.add(Order(portfolio_id=rit.id, symbol="AAPL", side=OrderSide.buy, type=OrderType.limit, qty=D(1),
                    limit_price=D(195), status=OrderStatus.new, role="entry"))
        news = NewsRow(link_key="lk1", title_key="tk1", title="Apple faces EU antitrust probe", provider="yahoo",
                       published_at=NOW - timedelta(days=1), symbols=["AAPL"], link="https://example.test/n1")
        s.add(news)
        await s.flush()
        s.add(NewsClassification(news_id=news.id, version=settings.version_of("qwen3-4b-instruct-2507"),
                                 model="qwen3-4b-instruct-2507", esito="ok", simbolo="AAPL", tipo="regolatorio",
                                 direzione="negativa", importanza=3, grave_modello=True, motivo="indagine UE"))
        s.add(CalendarEventRow(event_key="sec|x", source="sec_edgar", kind="filing", symbol="AAPL", title="10-Q",
                               event_date=date(2026, 11, 1), form="10-Q", link="https://example.test/10q"))
        await s.commit()
    await write_quote(redis, Quote("AAPL", D(199), D(201), D(200), NOW, "t"))

    class Env:
        pass

    e = Env()
    e.sm, e.redis, e.calls, e.replies, e.probe, e.router = sm, redis, calls, replies, probe, FakeRouter()
    e.rea, e.rit = rea.id, rit.id
    yield e
    await redis.delete("quote:AAPL")
    await redis.aclose()
    await engine.dispose()


async def portfolio(s, code, live=True) -> Portfolio:
    link = BrokerLink(name=f"L-{uuid.uuid4().hex[:8]}", kind="alpaca_live" if live else "alpaca_paper")
    s.add(link)
    await s.flush()
    p = Portfolio(name=f"{code}-{uuid.uuid4().hex[:6]}", code=code, broker_link_id=link.id)
    s.add(p)
    await s.flush()
    return p


async def setup(env, *, on=True, model=MODEL, telegram=False):
    async with env.sm() as s:
        await settings.save_switches(s, {"prima_dei_conti": on, "prima_dei_conti_telegram": telegram})
        if model:
            await settings.save_models(s, {"prima_dei_conti": model})
        await s.commit()


def job(env, t=NOW):
    return pdc.PrimaDeiContiJob(env.sm, env.redis, env.router, clock=lambda: t)


async def schede(env):
    async with env.sm() as s:
        return await pdc.load_schede(s)


async def outbox(env):
    async with env.sm() as s:
        return (await s.scalars(select(TelegramOutbox).order_by(TelegramOutbox.id))).all()


async def test_defaults_off_and_no_model(env):
    async with env.sm() as s:
        sw = await settings.load_switches(s)
        assert sw["prima_dei_conti"] is False and sw["prima_dei_conti_telegram"] is False
        models = await settings.load_models(s)
        assert models["prima_dei_conti"] is None and models["classificazione"] == "qwen3-4b-instruct-2507"
        with pytest.raises(SMTError):  # integrazione/usi-4-9: one error for every UNSET job (reason NO_MODEL)
            await settings.prepare(s, "prima_dei_conti")
        assert (await settings.save_models(s, {"prima_dei_conti": MODEL}))["prima_dei_conti"] == MODEL
        assert (await settings.save_models(s, {"prima_dei_conti": None}))["prima_dei_conti"] is None


async def test_switched_off_does_nothing(env):
    await setup(env, on=False)
    assert await job(env).tick() == {"esito": "spento"}
    assert env.calls == [] and env.router.calls == [] and await schede(env) == {}


async def test_no_model_does_nothing_and_says_so(env):
    await setup(env, model=None)
    assert await job(env).tick() == {"esito": "nessun modello scelto"}
    assert env.calls == [] and env.router.calls == []
    async with env.sm() as s:
        assert (await pdc.load_stato(s))["esito"] == "nessun modello scelto"
        out = await pdc.per_agente(s, uuid.uuid4(), None, today=NOW.date())
    assert out["schede"] == [] and "nessun modello" in out["stato"]["spiegazione"]


async def test_outside_hours_and_weekend(env):
    await setup(env)
    assert await job(env, datetime(2026, 12, 10, 12, 0, tzinfo=UTC)).tick() is None  # 13:00 Rome
    assert await job(env, datetime(2026, 12, 12, 18, 0, tzinfo=UTC)).tick() is None  # Saturday
    assert env.router.calls == []


async def test_card_with_checked_summary(env):
    await setup(env)
    st = await job(env).tick()
    assert st["esito"] == "ok" and st["preparate"] == 1 and st["conti_in_arrivo"] == 1 and st["titoli"] == 1
    syms, _, end = env.router.calls[0]
    assert syms == ["AAPL"] and end == REPORT  # the simulated MSFT is not a target
    card = (await schede(env))[f"AAPL|{REPORT.isoformat()}"]
    assert card["ora"] == "dopo la chiusura"
    assert card["consenso"] == {"eps_stimato": "1.52", "ricavi_stimati": "94500000000"}
    assert card["sorprese"] == [{"data": "2026-10-30", "eps_stimato": "1.60", "eps_effettivo": "1.64",
                                 "sorpresa_pct": "2.5"}]
    assert [n["titolo"] for n in card["notizie"]] == ["Apple faces EU antitrust probe"] and card["notizie"][0]["grave"]
    assert [d["tipo"] for d in card["documenti"]] == ["10-Q"]
    (p,) = card["posizioni"]
    assert (p["portafoglio"], p["qty"], p["prezzo"], p["stop"], p["distanza_stop_pct"], p["obiettivo"],
            p["distanza_obiettivo_pct"]) == ("REA", "10", "200", "180", "-10", "230", "15")
    assert card["osservazione"] == [{"portfolio_id": str(env.rit), "portafoglio": "RIT",
                                     "motivo": "ordine d'ingresso aperto"}]
    assert card["sintesi_esito"] == "ok" and card["modello"] == MODEL
    assert card["sintesi"]["rischi"] == ["Lo stop è il 10% sotto il prezzo."]
    assert len(env.calls) == 1 and env.calls[0]["model"] == MODEL
    assert "Apple faces EU antitrust probe" in env.calls[0]["messages"][-1]["content"]
    assert await outbox(env) == []  # Telegram off
    await job(env, NOW + timedelta(minutes=5)).tick()
    assert len(env.calls) == 1  # prepared once


async def test_summary_with_invented_number_is_dropped(env):
    await setup(env)
    env.replies.extend([reply(notizie="Ricavi attesi a 120 miliardi.", rischi=()),
                        reply(notizie="Ricavi attesi a 120 miliardi.", rischi=())])
    await job(env).tick()
    card = (await schede(env))[f"AAPL|{REPORT.isoformat()}"]
    assert card["sintesi"] is None and card["sintesi_esito"].startswith("scartata") and "120" in card["sintesi_esito"]
    assert len(env.calls) == 2


async def test_model_down_retried_then_final_and_telegram_once(env):
    await setup(env, telegram=True)
    env.probe["down"] = True
    for i in range(pdc.MAX_TENTATIVI):
        await job(env, NOW + timedelta(minutes=5 * i)).tick()
        card = (await schede(env))[f"AAPL|{REPORT.isoformat()}"]
        assert card["sintesi"] is None and card["sintesi_esito"] == pdc.NON_RAGGIUNGIBILE
        assert card["tentativi"] == i + 1
        assert len(await outbox(env)) == (1 if i == pdc.MAX_TENTATIVI - 1 else 0)  # sent when final
    rows = await outbox(env)
    assert rows[0].text.startswith("📅 PRIMA DEI CONTI · AAPL · venerdì 11/12, dopo la chiusura")
    assert "Sintesi del modello non disponibile: modello non raggiungibile" in rows[0].text
    assert rows[0].category == "live" and rows[0].source == "system:gpu"
    env.probe["down"] = False
    await job(env, NOW + timedelta(minutes=30)).tick()
    assert len(await outbox(env)) == 1 and env.calls == []  # final: neither asked again nor sent again


async def test_telegram_when_summary_ok(env):
    await setup(env, telegram=True)
    await job(env).tick()
    (row,) = await outbox(env)
    assert "• Lo stop è il 10% sotto il prezzo." in row.text and row.text.endswith("Informazione, non un ordine.")


async def test_calendar_failure_in_status(env):
    await setup(env)
    env.router.fail = True
    st = await job(env).tick()
    assert st["esito"] == "calendario dei risultati non leggibile" and env.calls == []


async def test_mcp_reader_filters_portfolios(env):
    await setup(env)
    await job(env).tick()
    async with env.sm() as s:
        both, rea_only, none = (Agent(name=f"a{i}-{uuid.uuid4().hex[:6]}", token_prefix=uuid.uuid4().hex[:8],
                                      token_hash="x") for i in range(3))
        s.add_all([both, rea_only, none])
        await s.flush()
        s.add_all([AgentPortfolio(agent_id=both.id, portfolio_id=env.rea, permission="read"),
                   AgentPortfolio(agent_id=both.id, portfolio_id=env.rit, permission="read"),
                   AgentPortfolio(agent_id=rea_only.id, portfolio_id=env.rea, permission="read")])
        await s.flush()
        out = await pdc.per_agente(s, both.id, None, today=NOW.date())
        (c,) = out["schede"]
        assert len(c["posizioni"]) == 1 and len(c["osservazione"]) == 1 and "RIT" in c["testo"]
        assert "inviata_at" not in c and out["nota"]
        (c,) = (await pdc.per_agente(s, rea_only.id, "AAPL", today=NOW.date()))["schede"]
        assert c["osservazione"] == [] and "RIT" not in c["testo"]
        assert (await pdc.per_agente(s, rea_only.id, "MSFT", today=NOW.date()))["schede"] == []
        assert (await pdc.per_agente(s, none.id, None, today=NOW.date()))["schede"] == []
        # cards are dropped KEEP_DAYS after the report
        later = REPORT + timedelta(days=pdc.KEEP_DAYS + 1)
        assert (await pdc.per_agente(s, both.id, None, today=later))["schede"] == []


async def test_no_titles(env):
    async with env.sm() as s:
        await s.execute(Position.__table__.delete())
        await s.execute(Order.__table__.delete())
        await s.commit()
    await setup(env)
    st = await job(env).tick()
    assert st["esito"] == "nessun titolo sui conti reali" and env.router.calls == []
    async with env.sm() as s:
        assert int(await s.scalar(select(func.count()).select_from(TelegramOutbox))) == 0
