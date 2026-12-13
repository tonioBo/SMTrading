"""Drill «Prezzi sospetti» (readiness campaign, 13/12/2026): a wrong price put in at the data
provider goes through the whole real chain, router -> quality guard -> cache -> order
processor, on a simulated portfolio. Crypto: its market is always open."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal as D

import httpx
import pytest
import redis.asyncio as aioredis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.activity.models import Activity
from smtrading.common.db import make_engine
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.connectors.models import Connector, ProviderPriority
from smtrading.engine.models import Fill, Order, OrderSide, OrderStatus, OrderType
from smtrading.engine.processor import OrderProcessor
from smtrading.engine.service import PlaceOrderRequest, place_order
from smtrading.events import dispatch_post_commit
from smtrading.instruments.models import AssetClass
from smtrading.marketdata.provider import DataProvider
from smtrading.marketdata.registry import PROVIDERS
from smtrading.marketdata.router import MarketDataRouter
from smtrading.marketdata.types import Capability, Quote
from smtrading.portfolios.service import create_portfolio
from smtrading.seed import run_seed

SYM = "BTC-USD"


class _P(DataProvider):
    capabilities = frozenset({Capability.quote})
    asset_classes = frozenset({AssetClass.crypto})
    price: object = D(100)

    def _default_symbol(self, symbol, asset_class):
        return symbol

    async def get_quotes(self, items):
        p = type(self).price
        if isinstance(p, Exception):
            raise p
        return {s: Quote(s, p - D("0.05"), p + D("0.05"), p, datetime.now(UTC), self.name)
                for s, _ in items}


class QA(_P):
    name = "qa"


class QB(_P):
    name = "qb"


class _Source:
    """The real router for the quotes, always asking the providers; a fixed exchange rate."""

    def __init__(self, router):
        self._router = router

    async def get_quotes(self, symbols, *, max_age_s=5):
        return await self._router.get_quotes(symbols, max_age_s=0)

    async def get_fx_rate(self, base, quote):
        return D(1)

    async def get_calendar(self, symbols, start, end):
        return []


class Drill:
    def __init__(self, sm, redis, qs, pid):
        self.sm, self.redis, self.qs, self.pid = sm, redis, qs, pid

    async def place(self, **kw):
        async with self.sm() as s:
            o = await place_order(
                s, self.qs, PlaceOrderRequest(portfolio_id=self.pid, symbol=SYM, **kw))
            await s.commit()
            await dispatch_post_commit(s, self.redis)
            return o.id

    async def sweep(self):
        """One pass of a fresh order processor over every open order."""
        await OrderProcessor(self.sm, self.redis, self.qs, min_eval_interval_s=0).sweep()

    async def status(self, oid):
        async with self.sm() as s:
            return (await s.get(Order, oid)).status

    async def fills(self, oid):
        async with self.sm() as s:
            return [f.price for f in await s.scalars(select(Fill).where(Fill.order_id == oid))]

    async def waits(self):
        async with self.sm() as s:
            return list(await s.scalars(
                select(Activity.summary).where(Activity.type == "order.quote_suspect")))


@pytest.fixture
async def drill(fresh_db, redis_url, monkeypatch):
    monkeypatch.setenv("SMT_DATABASE_URL", fresh_db)
    monkeypatch.setenv("SMT_REDIS_URL", redis_url)
    monkeypatch.setenv("SMT_MASTER_KEY", "test-master-key")
    for cls in (QA, QB):
        monkeypatch.setitem(PROVIDERS, cls.name, cls)
        monkeypatch.setattr(cls, "price", D(100))
    engine = make_engine(fresh_db)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    async with sm() as s:
        await run_seed(s)
        s.add_all([Connector(name=n, enabled=True) for n in ("qa", "qb")])
        await s.merge(ProviderPriority(asset_class=AssetClass.crypto,
                                       capability=Capability.quote, providers=["qa", "qb"]))
        p = await create_portfolio(s, name=f"P-{uuid.uuid4().hex[:8]}", initial_cash=D(100000),
                                   leverage=D(1), slippage_bps=0)
        await s.commit()
    redis = aioredis.from_url(redis_url, decode_responses=True)
    await redis.flushdb()
    async with httpx.AsyncClient() as http:
        d = Drill(sm, redis, _Source(MarketDataRouter(sm, redis, http)), p.id)
        d.buy = await d.place(side=OrderSide.buy, type=OrderType.market, qty=D(10))
        d.stop = await d.place(side=OrderSide.sell, type=OrderType.stop, qty=D(10),
                               stop_price=D(90))
        d.limit = await d.place(side=OrderSide.buy, type=OrderType.limit, qty=D(1),
                                limit_price=D(80))
        assert await d.status(d.buy) == OrderStatus.filled
        yield d
    await redis.aclose()
    await engine.dispose()


async def _nothing_fired(d):
    for oid in (d.stop, d.limit):
        assert await d.status(oid) == OrderStatus.pending
        assert await d.fills(oid) == []


async def test_a_wrong_price_of_one_source_is_replaced_by_the_other(drill):
    QA.price = D(40)  # -60%: below the stop and below the buy limit
    await drill.sweep()
    await _nothing_fired(drill)
    q = (await drill.qs.get_quotes([SYM]))[SYM]
    assert (q.provider, q.last, q.suspect) == ("qb", D(100), None)


async def test_an_unconfirmed_wrong_price_makes_every_order_wait(drill):
    QA.price, QB.price = D(40), RuntimeError("down")
    await drill.sweep()
    await _nothing_fired(drill)
    assert len(await drill.waits()) == 2  # the stop and the limit say why they wait
    with pytest.raises(SMTError) as e:  # nor can anybody buy on it
        await drill.place(side=OrderSide.buy, type=OrderType.market, qty=D(1))
    assert e.value.code == ErrorCode.STALE_QUOTE

    QA.price = D(100)  # the good price is back: nothing is left over
    await drill.sweep()
    await _nothing_fired(drill)


async def test_after_the_wrong_price_the_stop_still_protects(drill):
    QA.price, QB.price = D(40), RuntimeError("down")
    await drill.sweep()
    QA.price = D(89)  # a genuine fall, within the jump limit
    await drill.sweep()
    assert await drill.status(drill.stop) == OrderStatus.filled
    assert await drill.fills(drill.stop) == [D("88.95")]  # the true bid, not 40
    assert await drill.status(drill.limit) == OrderStatus.pending
