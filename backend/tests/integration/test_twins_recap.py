"""«Gemelli senza agenti», the evening recap on Telegram: one system message (category
`twins`) per trading day after the last relevant close, with the day's change and the
change since the twin's start of each original (agents) and its twin (rules), the
twin's trades of the day and «in liquidità» when it holds nothing. Idempotent per day
(`job_runs`), nothing on non-trading days, nothing (and nothing claimed) without an
active twin: no twin, archived twins, or past the campaign's end."""

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.campaigns.models import Campaign, CampaignPortfolio
from smtrading.common.db import make_engine
from smtrading.engine.execution import execute_fill
from smtrading.engine.models import Fill, OrderSide, OrderType
from smtrading.engine.quotesource import FakeMarketData
from smtrading.engine.service import PlaceOrderRequest, place_order
from smtrading.events import discard_post_commit
from smtrading.instruments.market_hours import set_closures
from smtrading.portfolios.models import Portfolio, PortfolioStatus
from smtrading.portfolios.service import create_portfolio
from smtrading.risk.models import EquitySnapshot, JobRun, SnapshotKind
from smtrading.seed import run_seed
from smtrading.telegram.config import TelegramConfig, save_config
from smtrading.telegram.models import TelegramOutbox
from smtrading.twins.recap import CATEGORY, JOB, TwinsRecap

D = Decimal
TOKEN = "123456:ABCdefGhIJKlmNoPQRstuVWxyz0123456789"
OPEN = datetime(2026, 11, 30, 15, 0, tzinfo=UTC)  # NASDAQ open (Monday)


@pytest.fixture(autouse=True)
def _no_closures():
    set_closures([])
    yield
    set_closures([])


@pytest.fixture
async def maker(fresh_db, redis_url, monkeypatch):
    from smtrading.common.config import get_settings
    for k, v in (("SMT_DATABASE_URL", fresh_db), ("SMT_REDIS_URL", redis_url),
                 ("SMT_MASTER_KEY", "test-master-key"),
                 ("SMT_ADMIN_EMAIL", "admin@example.com"),
                 ("SMT_ADMIN_PASSWORD", "test-password"), ("SMT_TZ", "Europe/Rome")):
        monkeypatch.setenv(k, v)
    get_settings.cache_clear()
    engine = make_engine(fresh_db)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    async with sm() as s:
        await run_seed(s)
        await s.execute(update(Portfolio).values(status=PortfolioStatus.archived))
        await save_config(s, TelegramConfig(bot_token=TOKEN, chat_id="-100123",
                                            enabled=True))
        await s.commit()
    yield sm
    await engine.dispose()


def _utc(day: int, h: int, m: int = 0, month: int = 11) -> datetime:
    return datetime(2026, month, day, h, m, tzinfo=UTC)


def _snap(s, pid, ts, equity) -> None:
    s.add(EquitySnapshot(portfolio_id=pid, ts=ts, kind=SnapshotKind.periodic,
                         equity_eur=D(equity), cash_eur=D(equity), exposure_eur=D(0),
                         margin_used_eur=D(0)))


async def _pair(s, name: str, cash: int, campaign: Campaign | None):
    original = await create_portfolio(s, name=name, initial_cash=D(cash))
    twin = await create_portfolio(s, name=f"Gemello · {name}", initial_cash=D(cash))
    twin.twin_of_id, twin.in_totals = original.id, False
    if campaign is not None:
        s.add(CampaignPortfolio(campaign_id=campaign.id, portfolio_id=original.id))
    await s.flush()
    return original.id, twin.id


async def _campaign(s, end=date(2026, 12, 22)) -> Campaign:
    c = Campaign(name=f"Campagna {uuid.uuid4().hex[:6]}", start_date=date(2026, 11, 23),
                 end_date=end, status="attiva")
    s.add(c)
    await s.flush()
    return c


async def _trade(s, qs, pid, side, qty) -> None:
    order = await place_order(s, qs, PlaceOrderRequest(
        portfolio_id=pid, symbol="AAPL", side=side, type=OrderType.limit, qty=D(qty),
        limit_price=D("250") if side == OrderSide.buy else D("150")), now=OPEN)
    quote = (await qs.get_quotes(["AAPL"]))["AAPL"]
    await execute_fill(s, qs, order.id, quote=quote)
    await s.flush()
    await s.execute(update(Fill).where(Fill.order_id == order.id).values(created_at=OPEN))


async def _setup(sm) -> dict:
    qs = FakeMarketData()
    qs.set_fx("EUR", "USD", D("1.25"))
    qs.set_quote("AAPL", D("199.90"), D("200.00"), D("199.95"))
    async with sm() as s:
        c = await _campaign(s)
        a_o, a_t = await _pair(s, "Alpaca", 10000, c)
        e_o, e_t = await _pair(s, "eToro", 20000, c)
        # Alpaca: the original moved before the twin's start (30/11 08:00): not counted
        _snap(s, a_o, _utc(27, 12), 9900)
        _snap(s, a_o, _utc(30, 7), 10000)
        _snap(s, a_o, _utc(30, 21, 30), 10011)
        _snap(s, a_o, _utc(1, 21, 30, 12), 10011)
        _snap(s, a_t, _utc(30, 8), 10000)
        _snap(s, a_t, _utc(30, 21, 30), 10000)
        _snap(s, a_t, _utc(1, 21, 30, 12), 10000)
        _snap(s, e_o, _utc(27, 12), 20000)
        _snap(s, e_o, _utc(30, 21, 30), 20046)
        _snap(s, e_o, _utc(1, 21, 30, 12), 20046)
        _snap(s, e_t, _utc(30, 8), 20000)
        _snap(s, e_t, _utc(30, 21, 30), 19970)
        _snap(s, e_t, _utc(1, 21, 30, 12), 20100)
        await _trade(s, qs, e_t, OrderSide.buy, 1)
        await _trade(s, qs, e_t, OrderSide.buy, 1)
        await _trade(s, qs, e_t, OrderSide.sell, 1)
        discard_post_commit(s)
        await s.commit()
    return {"alpaca": (a_o, a_t), "etoro": (e_o, e_t), "campaign": c.id}


async def _messages(sm) -> list[TelegramOutbox]:
    async with sm() as s:
        return list(await s.scalars(select(TelegramOutbox).where(
            TelegramOutbox.category == CATEGORY).order_by(TelegramOutbox.id)))


async def _claims(sm) -> set[str]:
    async with sm() as s:
        return set(await s.scalars(select(JobRun.key).where(JobRun.job == JOB)))


def _recap(sm, at: datetime) -> TwinsRecap:
    return TwinsRecap(sm, clock=lambda: at, tz="Europe/Rome")


async def test_daily_and_cumulative_recap_once_per_trading_day(maker):
    await _setup(maker)
    # before the US close + 40 minutes: nothing
    await _recap(maker, _utc(30, 21, 35)).tick()
    assert await _messages(maker) == [] and await _claims(maker) == set()

    await _recap(maker, _utc(30, 21, 45)).tick()
    [first] = await _messages(maker)
    assert first.source == "system" and first.level == "info"
    assert first.text == (
        "🧪 Gemelli senza agenti — 30/11\n"
        "Oggi · originale (agenti) / gemello (regole):\n"
        "• Alpaca: +0,11% / 0,00% (gemello in liquidità)\n"
        "• eToro: +0,23% / −0,15% · gemello: 2 acquisti, 1 vendita\n"
        "Dall'inizio (30/11): Alpaca +0,11% / 0,00% · eToro +0,23% / −0,15% "
        "→ agenti avanti di 0,25 punti in media")
    # a restart the same evening: a new scheduler, nothing twice
    await _recap(maker, _utc(30, 22, 30)).tick()
    assert len(await _messages(maker)) == 1
    assert await _claims(maker) == {"2026-11-30"}

    # the next day: the day's change from the previous recap, the cumulative from the start
    await _recap(maker, _utc(1, 21, 45, 12)).tick()
    second = (await _messages(maker))[-1]
    assert second.text == (
        "🧪 Gemelli senza agenti — 01/12\n"
        "Oggi · originale (agenti) / gemello (regole):\n"
        "• Alpaca: 0,00% / 0,00% (gemello in liquidità)\n"
        "• eToro: 0,00% / +0,65%\n"
        "Dall'inizio (30/11): Alpaca +0,11% / 0,00% · eToro +0,23% / +0,50% "
        "→ regole avanti di 0,08 punti in media")


async def test_no_recap_on_weekends_and_without_telegram(maker):
    await _setup(maker)
    await _recap(maker, _utc(28, 22)).tick()  # Saturday
    await _recap(maker, _utc(29, 22)).tick()  # Sunday
    assert await _messages(maker) == [] and await _claims(maker) == set()
    async with maker() as s:
        await save_config(s, TelegramConfig(bot_token=TOKEN, chat_id="-100123",
                                            enabled=False))
        await s.commit()
    await _recap(maker, _utc(30, 21, 45)).tick()
    assert await _messages(maker) == [] and await _claims(maker) == set()


async def test_no_recap_without_active_twins(maker):
    # no twin at all
    await _recap(maker, _utc(30, 21, 45)).tick()
    assert await _messages(maker) == [] and await _claims(maker) == set()

    ids = await _setup(maker)
    # past the campaign's end (22/12): the recap stops by itself
    await _recap(maker, _utc(23, 21, 45, 12)).tick()
    assert await _messages(maker) == [] and await _claims(maker) == set()

    # twins archived: nothing either
    async with maker() as s:
        await s.execute(update(Portfolio).where(
            Portfolio.id.in_([ids["alpaca"][1], ids["etoro"][1]]))
            .values(status=PortfolioStatus.archived))
        await s.commit()
    await _recap(maker, _utc(30, 21, 45)).tick()
    assert await _messages(maker) == [] and await _claims(maker) == set()
