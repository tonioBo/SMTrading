"""The sentinel on the real-money holdings: one Telegram alert for a grave, verified news item on a title held on a
real-money portfolio, at most one per title every 6 hours (the rest in the next round's summary), never for news
older than 24 hours."""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import pytest
from redis.asyncio import Redis
from sqlalchemy import select

from smtrading.brokers.models import BrokerLink
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.marketdata.cache import write_quote
from smtrading.marketdata.types import Quote
from smtrading.newsllm import alerts
from smtrading.newsllm.models import NewsClassification
from smtrading.portfolios.models import Portfolio
from smtrading.positions.models import Position
from smtrading.storico.dati_models import NewsRow
from smtrading.telegram.models import TelegramOutbox

NOW = datetime(2026, 12, 8, 15, 0, tzinfo=UTC)
TZ = "Europe/Rome"


@pytest.fixture
async def redis(redis_url):
    r = Redis.from_url(redis_url)
    yield r
    await r.delete("quote:TSLA")
    await r.aclose()


async def held(session, symbol="TSLA", *, live=True, qty="10", avg="400") -> Portfolio:
    if await session.get(Instrument, symbol) is None:
        session.add(Instrument(symbol=symbol, name=f"{symbol} Inc.", asset_class=AssetClass.us_equity,
                               market="NASDAQ", currency="USD"))
    link = BrokerLink(name=f"L-{uuid.uuid4().hex[:8]}", kind="alpaca_live" if live else "alpaca_paper")
    session.add(link)
    await session.flush()
    p = Portfolio(name=f"REA-{uuid.uuid4().hex[:6]}", code="REA", broker_link_id=link.id)
    session.add(p)
    await session.flush()
    session.add(Position(portfolio_id=p.id, symbol=symbol, qty=D(qty), avg_price=D(avg)))
    await session.flush()
    return p


async def grave(session, title, *, symbol="TSLA", hours_ago=1, grave_modello=False, grave_regola=True,
                verified=True) -> NewsClassification:
    n = NewsRow(link_key=f"lk-{uuid.uuid4().hex}", title_key=f"tk-{uuid.uuid4().hex}", title=title,
                provider="yahoo", published_at=NOW - timedelta(hours=hours_ago), link="https://example.test/n",
                symbols=["BNP.PA"])
    session.add(n)
    await session.flush()
    c = NewsClassification(news_id=n.id, version="v", model="m", esito="ok", simbolo_modello=symbol,
                           simbolo=symbol if verified else None, tipo="giudizio_analisti", direzione="negativa",
                           importanza=3, grave_modello=grave_modello, grave_regola=grave_regola,
                           motivo="Downgrade a Underperform")
    session.add(c)
    await session.flush()
    return c


async def outbox(session) -> list[TelegramOutbox]:
    return list((await session.scalars(select(TelegramOutbox).where(TelegramOutbox.source == "system:gpu")
                                       .order_by(TelegramOutbox.id))).all())


async def test_alert_for_grave_news_on_real_holding(db_session, redis):
    await held(db_session)
    await write_quote(redis, Quote("TSLA", D(439), D(441), D(440), NOW, "t"))
    c = await grave(db_session, "BNP Paribas cuts Tesla to Underperform")
    out = await alerts.sentinel_alerts(db_session, redis, [c.id], now=NOW, tz=TZ)
    assert out == {"avvisi": 1, "riepilogo": 0}
    [m] = await outbox(db_session)
    assert m.category == "live" and m.text.startswith("🗞 REALE · notizia grave su TSLA")
    assert "BNP Paribas cuts Tesla to Underperform" in m.text and "+10,0%" in m.text
    assert m.text.endswith("Informazione, non un ordine.")
    assert c.avviso == "inviato" and c.avvisato_at == NOW


async def test_one_alert_per_symbol_per_6h_rest_in_summary(db_session, redis):
    await held(db_session)
    rows = [await grave(db_session, f"Tesla downgrade by BNP, take {i}", hours_ago=i) for i in range(1, 5)]
    out = await alerts.sentinel_alerts(db_session, redis, [r.id for r in rows], now=NOW, tz=TZ)
    assert out == {"avvisi": 1, "riepilogo": 0}
    assert [r.avviso for r in rows] == ["inviato", "in_riepilogo", "in_riepilogo", "in_riepilogo"]
    # the next round: the summary of the three, no new alert even for a new grave news item within 6 h
    later = await grave(db_session, "Another Tesla downgrade", hours_ago=0)
    out = await alerts.sentinel_alerts(db_session, redis, [later.id], now=NOW + timedelta(minutes=15), tz=TZ)
    assert out == {"avvisi": 0, "riepilogo": 3}
    msgs = await outbox(db_session)
    assert len(msgs) == 2 and msgs[1].text.startswith("🗞 Altre notizie gravi già segnalate")
    assert msgs[1].text.count("• TSLA") == 3
    assert later.avviso == "in_riepilogo"
    # after 6 hours a new grave news item is an alert again
    fresh = await grave(db_session, "Tesla probe opened", hours_ago=0)
    out = await alerts.sentinel_alerts(db_session, redis, [fresh.id], now=NOW + timedelta(hours=6, minutes=1),
                                       tz=TZ)
    assert out["avvisi"] == 1


async def test_no_alert_for_news_older_than_24h(db_session, redis):
    await held(db_session)
    c = await grave(db_session, "Old Tesla downgrade", hours_ago=25)
    out = await alerts.sentinel_alerts(db_session, redis, [c.id], now=NOW, tz=TZ)
    assert out == {"avvisi": 0, "riepilogo": 0} and c.avviso is None and await outbox(db_session) == []


async def test_no_second_alert_for_the_same_news_after_a_version_change(db_session, redis):
    """A new prompt or model re-reads the last 48 hours: a news item already told (alert or summary) under the old
    version is not told again, even 7 hours later."""
    await held(db_session)
    told = await grave(db_session, "Tesla downgrade", hours_ago=8)
    told.avviso, told.avvisato_at = "inviato", NOW - timedelta(hours=7)
    summed = await grave(db_session, "Tesla, Barclays taglia", hours_ago=8)
    summed.avviso = "riepilogato"
    again = []
    for old in (told, summed):
        c = NewsClassification(news_id=old.news_id, version="v2", model="m", esito="ok", simbolo_modello="TSLA",
                               simbolo="TSLA", tipo="giudizio_analisti", direzione="negativa", importanza=3,
                               grave_regola=True, motivo="Downgrade")
        db_session.add(c)
        again.append(c)
    await db_session.flush()
    out = await alerts.sentinel_alerts(db_session, redis, [c.id for c in again], now=NOW, tz=TZ)
    assert out == {"avvisi": 0, "riepilogo": 0} and await outbox(db_session) == []
    assert [c.avviso for c in again] == [None, None]


async def test_no_alert_without_verified_symbol_or_not_held_or_paper_portfolio(db_session, redis):
    await held(db_session, "AAPL", live=False)  # a paper portfolio
    a = await grave(db_session, "Tesla downgrade", verified=False)
    b = await grave(db_session, "Nvidia downgrade", symbol="NVDA")  # not held
    c = await grave(db_session, "Apple downgrade", symbol="AAPL")  # held on paper only
    d = await grave(db_session, "Tesla news", grave_regola=False)  # not grave
    out = await alerts.sentinel_alerts(db_session, redis, [a.id, b.id, c.id, d.id], now=NOW, tz=TZ)
    assert out == {"avvisi": 0, "riepilogo": 0} and await outbox(db_session) == []


def test_render_alert_layout():
    text = alerts.render_alert(
        symbol="TSLA", title="BNP Paribas cuts Tesla to Underperform", link="https://example.test/a",
        tipo="giudizio_analisti", motivo="Downgrade", holdings=[("REA", D(10), D("-3.25")), ("RIT", D(2), None)])
    assert text.splitlines() == [
        "🗞 REALE · notizia grave su TSLA",
        "BNP Paribas cuts Tesla to Underperform",
        "REA: 10 in posizione, -3,3%",
        "RIT: 2 in posizione, risultato non disponibile",
        "Tipo: giudizio analisti · Downgrade",
        "https://example.test/a",
        "Informazione, non un ordine.",
    ]
