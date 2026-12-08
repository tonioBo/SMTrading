"""Owner decision of 08/12: a real-money portfolio that reaches its daily loss limit sends
at once (day or night, audible) a `🔴 REALE · perdita giornaliera` Telegram message with
the loss, the limit and the open positions; one per portfolio per local day, nothing closed
(respx only: the real Telegram API is never called)."""

import json
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
import respx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.activity.models import Activity
from smtrading.brokers.models import BrokerLink
from smtrading.common.db import make_engine
from smtrading.corporate.snapshots import ensure_day_open
from smtrading.engine.execution import execute_fill
from smtrading.engine.models import Order, OrderSide, OrderStatus, OrderType
from smtrading.engine.quotesource import FakeQuoteSource
from smtrading.events import discard_post_commit
from smtrading.portfolios.models import Portfolio, PortfolioStatus
from smtrading.portfolios.service import create_portfolio
from smtrading.risk.daily_loss import check_daily_loss
from smtrading.seed import run_seed
from smtrading.telegram import config as tg_config
from smtrading.telegram.client import API_URL
from smtrading.telegram.config import TelegramConfig, save_config
from smtrading.telegram.models import TelegramOutbox
from smtrading.telegram.planner import TelegramPlanner
from smtrading.telegram.sender import OutboxSender

D = Decimal
TOKEN = "123456789:AAHsecretSECRETsecret_SECRET-1234567"
SEND_URL = f"{API_URL}/bot{TOKEN}/sendMessage"
CHAT = "-100123"
TZ = "Europe/Rome"
NOW = datetime(2026, 11, 10, 10, 0, tzinfo=UTC)  # Tuesday 11:00 Rome, MTA open
# 23:30 Rome, quiet hours (the sender's clock: after the outbox rows' real creation time)
NIGHT = datetime(2027, 3, 10, 22, 30, tzinfo=UTC)
SENTENCE = "Aperture bloccate fino a mezzanotte; le posizioni aperte restano: decidi tu."


class Clock:
    def __init__(self, t: datetime):
        self.t = t

    def __call__(self) -> datetime:
        return self.t


@pytest.fixture(autouse=True)
def _clear_warned():
    tg_config._warned.clear()
    yield
    tg_config._warned.clear()


@pytest.fixture
async def maker(fresh_db, redis_url, monkeypatch):
    monkeypatch.setenv("SMT_DATABASE_URL", fresh_db)
    monkeypatch.setenv("SMT_REDIS_URL", redis_url)
    monkeypatch.setenv("SMT_MASTER_KEY", "test-master-key")
    monkeypatch.setenv("SMT_ADMIN_EMAIL", "admin@example.com")
    monkeypatch.setenv("SMT_ADMIN_PASSWORD", "test-password")
    engine = make_engine(fresh_db)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    async with sm() as s:
        await run_seed(s)
        await save_config(s, TelegramConfig(bot_token=TOKEN, chat_id=CHAT, enabled=True))
        await s.commit()
    yield sm
    await engine.dispose()


@pytest.fixture
def qs():
    q = FakeQuoteSource()
    q.set_fx("EUR", "USD", D("1.25"))
    q.set_quote("ENI.MI", D("14.995"), D("15.005"), None)
    return q


async def _portfolio(maker, qs, *, kind: str | None) -> uuid.UUID:
    """100k EUR, 90k of them in 6000 ENI.MI, the day open taken at NOW."""
    async with maker() as s:
        p = await create_portfolio(s, name=f"Reale {uuid.uuid4().hex[:6]}",
                                   initial_cash=D(100000))
        if kind is not None:
            link = BrokerLink(name=f"L-{uuid.uuid4().hex[:8]}", kind=kind,
                              live_state="armed" if kind.endswith("_live") else None)
            s.add(link)
            await s.flush()
            p.broker_link_id = link.id
        o = Order(portfolio_id=p.id, symbol="ENI.MI", side=OrderSide.buy,
                  type=OrderType.market, qty=D(6000), status=OrderStatus.new)
        s.add(o)
        await s.flush()
        quote = (await qs.get_quotes(["ENI.MI"]))["ENI.MI"]
        assert await execute_fill(s, qs, o.id, quote=quote) is not None
        await ensure_day_open(s, qs, p, NOW)
        discard_post_commit(s)
        await s.commit()
        return p.id


async def _check(maker, qs, pid, now=NOW) -> bool:
    async with maker() as s:
        p = await s.get(Portfolio, pid, with_for_update=True)
        hit = await check_daily_loss(s, qs, p, now)
        discard_post_commit(s)
        await s.commit()
        return hit


async def _activities(maker, pid) -> list[Activity]:
    async with maker() as s:
        return list(await s.scalars(
            select(Activity).where(Activity.portfolio_id == pid,
                                   Activity.type.in_(("daily_loss", "live.daily_loss")))
            .order_by(Activity.id)))


async def _unlock(maker, pid) -> None:
    async with maker() as s:
        p = await s.get(Portfolio, pid)
        p.status, p.reduce_only_reason, p.reduce_only_until = PortfolioStatus.active, None, None
        await s.commit()


def _crash(qs) -> None:
    qs.set_quote("ENI.MI", D("13.295"), D("13.305"), None)  # -10.2k: over the 10% limit


async def test_real_portfolio_daily_loss_alert_sent_at_once_loud_at_night(maker, qs):
    pid = await _portfolio(maker, qs, kind="alpaca_live")
    _crash(qs)
    assert await _check(maker, qs, pid) is True

    live, generic = await _activities(maker, pid)
    assert (generic.type, live.type) == ("daily_loss", "live.daily_loss")
    assert generic.data["live_alert"] is True
    assert live.level == "critical"
    assert live.data["day"] == "2026-11-10"
    [pos] = live.data["positions"]
    assert pos["symbol"] == "ENI.MI" and D(pos["qty"]) == 6000
    assert D(pos["unrealized_pnl_eur"]) < -10000
    assert D(live.data["loss_eur"]) > D(10000)
    assert D(live.data["limit_pct"]) == 10
    assert "mezzanotte" in live.summary

    # planned at 23:30 Rome: the live alert is queued at once, the plain one skipped
    clock = Clock(NIGHT)
    assert await TelegramPlanner(maker, clock=clock, tz=TZ).tick() >= 2
    live, generic = await _activities(maker, pid)
    assert (generic.telegram, live.telegram) == ("skipped", "queued")
    with respx.mock(assert_all_mocked=True) as mock:
        route = mock.post(SEND_URL).mock(return_value=httpx.Response(
            200, json={"ok": True, "result": {"message_id": 7}}))
        async with httpx.AsyncClient() as http:
            sender = OutboxSender(maker, http, clock=clock, tz=TZ)
            while await sender.tick():
                pass
    bodies = [json.loads(c.request.content) for c in route.calls]
    [body] = [b for b in bodies if b["text"].startswith("🔴 REALE · perdita giornaliera")]
    assert body["disable_notification"] is False  # audible in the quiet hours too
    text = body["text"]
    assert "Perdita di oggi: " in text
    assert "Limite giornaliero: " in text and "€ (10%) · raggiunto al " in text
    assert "• ENI.MI 6000: -" in text
    assert SENTENCE in text
    # nothing closed: the position is still there
    async with maker() as s:
        assert (await s.scalar(select(Order.id).where(
            Order.portfolio_id == pid, Order.side == OrderSide.sell))) is None


async def test_one_alert_per_portfolio_per_local_day(maker, qs):
    pid = await _portfolio(maker, qs, kind="alpaca_live")
    _crash(qs)
    assert await _check(maker, qs, pid) is True
    await _unlock(maker, pid)  # the admin unlocks it, the loss is still there
    assert await _check(maker, qs, pid, NOW + timedelta(hours=2)) is True
    rows = await _activities(maker, pid)
    assert [a.type for a in rows] == ["live.daily_loss", "daily_loss", "daily_loss"]
    assert rows[2].data["live_alert"] is True  # told once already: its plain row skipped
    async with maker() as s:  # the next local day: a new alert
        await ensure_day_open(s, qs, await s.get(Portfolio, pid), NOW + timedelta(days=1))
        await s.commit()
    await _unlock(maker, pid)
    qs.set_quote("ENI.MI", D("10.995"), D("11.005"), None)  # -13.8k on a ~89.8k open
    assert await _check(maker, qs, pid, NOW + timedelta(days=1)) is True
    live = [a for a in await _activities(maker, pid) if a.type == "live.daily_loss"]
    assert [a.data["day"] for a in live] == ["2026-11-10", "2026-11-11"]


@pytest.mark.parametrize("kind", [None, "alpaca_paper"])
async def test_paper_portfolio_keeps_the_plain_alert(maker, qs, kind):
    pid = await _portfolio(maker, qs, kind=kind)
    _crash(qs)
    assert await _check(maker, qs, pid) is True
    [generic] = await _activities(maker, pid)
    assert generic.type == "daily_loss" and not generic.data.get("live_alert")
    await TelegramPlanner(maker, clock=Clock(NOW), tz=TZ).tick()
    [generic] = await _activities(maker, pid)
    assert generic.telegram == "queued"
    async with maker() as s:
        texts = list(await s.scalars(select(TelegramOutbox.text)))
    assert not any(t.startswith("🔴 REALE") for t in texts)


async def test_alert_failure_never_blocks_the_reduce_only(maker, qs, monkeypatch):
    from smtrading.brokers.live import loss_alert

    def boom(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(loss_alert, "_positions", boom)
    pid = await _portfolio(maker, qs, kind="alpaca_live")
    _crash(qs)
    assert await _check(maker, qs, pid) is True
    async with maker() as s:
        assert (await s.get(Portfolio, pid)).status == PortfolioStatus.reduce_only
    [generic] = await _activities(maker, pid)
    assert not generic.data.get("live_alert")  # the plain critical message goes instead
