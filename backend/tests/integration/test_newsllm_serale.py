"""E10, the evening message of the grave news (importance 3) on the titles we neither hold nor watch on a real-money
account (owner 13/12): one silent Telegram message, each fact once, nothing when empty, a switch on the GPU page; the
sentinel's alerts on our own titles stay as they are."""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import pytest
from redis.asyncio import Redis
from sqlalchemy import select

from smtrading.brokers.models import BrokerLink
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.newsllm import serale
from smtrading.newsllm.models import NewsClassification, NewsFact, NewsFactMember
from smtrading.portfolios.models import Portfolio
from smtrading.positions.models import Position
from smtrading.storico.dati_models import NewsRow
from smtrading.telegram.models import TelegramOutbox

NOW = datetime(2031, 3, 12, 21, 20, tzinfo=UTC)  # 22:20 Rome, a Wednesday


@pytest.fixture
async def redis(redis_url):
    r = Redis.from_url(redis_url)
    yield r
    await r.aclose()


async def _instrument(s, symbol):
    if await s.get(Instrument, symbol) is None:
        s.add(Instrument(symbol=symbol, name=f"{symbol} Inc.", asset_class=AssetClass.us_equity, market="NASDAQ",
                         currency="USD"))
        await s.flush()


async def _held(s, symbol, *, live=True):
    await _instrument(s, symbol)
    link = BrokerLink(name=f"L-{uuid.uuid4().hex[:8]}", kind="alpaca_live" if live else "alpaca_paper")
    s.add(link)
    await s.flush()
    p = Portfolio(name=f"P-{uuid.uuid4().hex[:6]}", code="REA" if live else None, broker_link_id=link.id)
    s.add(p)
    await s.flush()
    s.add(Position(portfolio_id=p.id, symbol=symbol, qty=D(3), avg_price=D(100)))
    await s.flush()


async def _news(s, title, symbol, *, importanza=3, grave=True, hours_ago=2, riassunto=None, fatto=None,
                avviso=None, corrente=True) -> NewsClassification:
    n = NewsRow(link_key=f"lk-{uuid.uuid4().hex}", title_key=f"tk-{uuid.uuid4().hex}", title=title,
                provider="yahoo", published_at=NOW - timedelta(hours=hours_ago), link="https://example.test/n",
                symbols=[symbol])
    s.add(n)
    await s.flush()
    c = NewsClassification(news_id=n.id, version="v", model="m", esito="ok", simbolo=symbol, tipo="legale_regolatorio",
                           direzione="negativa", importanza=importanza, grave_modello=False, grave_regola=grave,
                           motivo="Indagine", riassunto=riassunto, corrente=corrente, avviso=avviso)
    s.add(c)
    if fatto is not None:
        s.add(NewsFactMember(news_id=n.id, fatto_id=fatto.id, chiave=f"k-{uuid.uuid4().hex[:8]}", simbolo=symbol,
                             published_at=n.published_at, come="titolo"))
    await s.flush()
    return c


async def _fact(s, symbol) -> NewsFact:
    f = NewsFact(simbolo=symbol, prima_at=NOW - timedelta(hours=3), ultima_at=NOW - timedelta(hours=1), n_fonti=2)
    s.add(f)
    await s.flush()
    return f


async def test_only_grave_importance_3_news_on_titles_not_ours_once_per_fact(db_session, redis):
    s = db_session
    await _held(s, "TSLA")
    await _held(s, "MSTR", live=False)  # held on a simulated portfolio only: not ours
    fact = await _fact(s, "COIN")
    await _news(s, "Coinbase hacked, 17,000 XBT drained", "COIN", riassunto="Una falla su Coinbase: 17.000 XBT rubati.",
                fatto=fact, hours_ago=3)
    await _news(s, "Coinbase hack: attackers drain 17,000 XBT", "COIN", riassunto="Stesso fatto, altra fonte.",
                fatto=fact, hours_ago=1)
    await _news(s, "Strategy faces SEC probe", "MSTR")
    await _news(s, "Tesla recalls 2 million cars", "TSLA")  # ours: the sentinel tells it
    await _news(s, "Pfizer misses estimates", "PFE", importanza=2)  # not importance 3
    await _news(s, "Is Nvidia a sell? Analysts debate", "NVDA", grave=False)  # not grave
    await _news(s, "Boeing old news", "BA", hours_ago=30)  # out of the day
    await _news(s, "Intel told already", "INTC", avviso="inviato")
    await _news(s, "AMD old reading", "AMD", corrente=False)
    text = await serale.build(s, redis, NOW)
    assert text is not None
    lines = text.split("\n")
    assert lines[0] == "🗞 Notizie gravi di oggi su titoli che non abbiamo (2)"
    body = [line for line in lines if line.startswith("• ")]
    assert body == ["• COIN: Stesso fatto, altra fonte.", "• MSTR: Strategy faces SEC probe"]  # newest first
    for absent in ("TSLA", "PFE", "NVDA", "BA:", "INTC", "AMD"):
        assert absent not in text
    assert text.endswith("Informazione, non un ordine.")


async def test_nothing_when_empty_and_the_job_sends_once_silent(db_session, redis, monkeypatch):
    s = db_session
    assert "XYZQ" not in (await serale.build(s, redis, NOW) or "")
    await _instrument(s, "XYZQ")
    await _news(s, "XYZQ files for bankruptcy", "XYZQ", riassunto="XYZQ chiede il fallimento.")
    before = NOW.replace(hour=20, minute=0)  # 21:00 Rome: not yet
    assert await serale.send(s, redis, before, on=True) is False
    assert await serale.send(s, redis, NOW, on=False) is False  # switched off
    assert await serale.send(s, redis, NOW, on=True) is True
    assert await serale.send(s, redis, NOW + timedelta(minutes=5), on=True) is False  # once a day
    rows = list(await s.scalars(select(TelegramOutbox).where(TelegramOutbox.category == serale.CATEGORY)))
    assert len(rows) == 1 and "• XYZQ: XYZQ chiede il fallimento." in rows[0].text
    from smtrading.telegram.outbox import sent_silent
    assert sent_silent(rows[0], quiet=False)
