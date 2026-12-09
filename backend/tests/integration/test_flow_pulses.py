"""The per-minute totals of the «Fiume dei flussi» (`flow.pulses`, 02/12): counted per minute and read once the
minute is over; the price history's writes (Prezzi → Storico prezzi), the portal's own Yahoo calls (the Yahoo
connector's pulse), the process default for writers without a Redis, and the system's own orders starting at
«Sorveglianza»."""

import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import pytest
from general_view import any_river  # noqa: F401  (the fixture)
from redis.asyncio import Redis

from smtrading.flow import pulses
from smtrading.flow.events import collect_events, flow_events

pytestmark = pytest.mark.usefixtures("any_river")  # owner 09/12: see general_view

T = datetime(2031, 3, 4, 15, 0, tzinfo=UTC)  # a minute's start
MIN = timedelta(minutes=1)


@pytest.fixture
async def redis(redis_url):
    r = Redis.from_url(redis_url)
    await pulses.clear(r)
    yield r
    await pulses.clear(r)
    pulses.install(None)
    await r.aclose()


async def test_minutes_are_read_once_over(redis):
    await pulses.add(redis, pulses.STORICO_R, "1m", now=T)
    await pulses.add(redis, pulses.STORICO_R, "1m", now=T + timedelta(seconds=59))
    await pulses.add(redis, pulses.PC_TASK, "goals", ok=False, now=T + MIN)
    assert await pulses.read(redis, T, T + MIN - timedelta(seconds=1)) == []  # not over yet
    rows = await pulses.read(redis, T - MIN, T + 2 * MIN)
    assert [(p.kind, p.values, p.outcome, p.n, p.end) for p in rows] == [
        ("storico_r", ("1m",), "ok", 2, T + MIN), ("pc_task", ("goals",), "error", 1, T + 2 * MIN)]
    assert [p.kind for p in await pulses.read(redis, T - MIN, T + 2 * MIN, kinds={"pc_task"})] == ["pc_task"]
    events = await collect_events(_NoDb(), since=T - MIN, until=T + 2 * MIN, limit=10, redis=redis)
    assert [(e["path"], e["count"]) for e in events] == [(["sp", "px"], 2), (["sorv", "pc"], 1)]


async def test_the_process_default_serves_writers_without_redis(redis):
    await pulses.add(None, pulses.PC_READ, "costs", now=T)  # nothing installed: nothing counted
    assert await pulses.counted(redis, pulses.PC_READ) == []
    pulses.install(redis)
    await pulses.add(None, pulses.PC_READ, "costs", now=T)
    assert await pulses.counted(redis, pulses.PC_READ) == [("costs", "ok", 1)]


# -- the price history's writes -----------------------------------------------------------------------------------


class _Result:
    rowcount = 3


class _Session:
    def __init__(self, fail: bool) -> None:
        self.fail = fail

    async def execute(self, *a, **kw):
        if self.fail:
            raise RuntimeError("database down")
        return _Result()

    async def commit(self):
        pass


def _sessionmaker(fail: bool):
    @asynccontextmanager
    async def sm():
        yield _Session(fail)
    return sm


async def test_tick_flushes_count_on_the_river(redis):
    from smtrading.storico.writer import TickWriter

    now = datetime.now(UTC)
    ok = TickWriter(_sessionmaker(False), redis=redis)
    ok._q.extend([("AAPL", now, D(1), D(2), D(1), "alpaca")] * 3)
    assert await ok.flush() == 3
    assert await ok.flush() == 0  # nothing to write: not counted
    bad = TickWriter(_sessionmaker(True), redis=redis)
    bad._q.append(("AAPL", now, D(1), D(2), D(1), "alpaca"))
    await bad.flush()
    assert await pulses.counted(redis, pulses.STORICO_W) == [
        ("flush", "error", 1), ("flush", "ok", 1), ("prezzi", "ok", 3)]
    end = datetime.fromtimestamp((int(now.timestamp()) // 60 + 1) * 60, UTC)
    events = [e for e in await collect_events(_NoDb(), since=end - MIN, until=end, limit=10, redis=redis)
              if e["kind"] == "storico_w"]
    assert sorted((e["outcome"], e["hops"][0], e["count"]) for e in events) == [
        ("error", "storico: nessuna riga nuova", 1), ("ok", "storico: 3 prezzi", 1)]
    assert all(e["path"] == ["px", "sp"] for e in events)


async def test_rows_dropped_from_a_full_queue_mark_the_next_flush(redis):
    from smtrading.storico.writer import TickWriter

    w = TickWriter(_sessionmaker(False), redis=redis)
    w._q.append(("AAPL", datetime.now(UTC), D(1), D(2), D(1), "alpaca"))
    w.dropped = 7  # a full queue dropped rows since the last flush
    await w.flush()
    assert ("flush", "error", 1) in await pulses.counted(redis, pulses.STORICO_W)


# -- the portal's own Yahoo calls -----------------------------------------------------------------------------------


class _Raw:
    fail = False

    def quote(self, symbols, fields):
        if self.fail:
            raise RuntimeError("yahoo down")
        return [{"symbol": s} for s in symbols]

    def spark(self, symbols, range_, interval):
        return {}

    def chart(self, symbol, range_, interval):
        return {}


async def test_portal_yahoo_calls_pulse_the_yahoo_connector(redis):
    from smtrading.marketsportal.yahoo import PortalYahoo, PortalYahooUnavailable

    raw = _Raw()
    y = PortalYahoo(redis, None, raw=raw)

    async def open_gate():
        return None

    y._gate = open_gate  # the allowance is the router's business: tested apart
    assert set(await y.quotes(["^GSPC"], [])) == {"^GSPC"}
    await y.spark(["^GSPC"], "1d", "5m")
    raw.fail = True
    with pytest.raises(PortalYahooUnavailable):
        await y.quotes(["^GSPC"], [])
    assert await pulses.counted(redis, pulses.CONN) == [
        ("yahoo", "quote", "error", 1), ("yahoo", "quote", "ok", 1), ("yahoo", "spark", "ok", 1)]


# -- the system's own orders ----------------------------------------------------------------------------------------


async def test_system_orders_start_at_sorveglianza(db_session):
    from smtrading.brokers.models import BrokerLink
    from smtrading.engine.models import Order, OrderSide, OrderStatus, OrderType
    from smtrading.instruments.models import AssetClass, Instrument
    from smtrading.portfolios.models import Portfolio

    sym = f"FP{uuid.uuid4().hex[:6].upper()}"
    db_session.add(Instrument(symbol=sym, name=sym, asset_class=AssetClass.us_equity, market="US",
                              currency="USD"))
    link = BrokerLink(name=f"L-{uuid.uuid4().hex[:6]}", kind="alpaca_paper")
    db_session.add(link)
    await db_session.flush()
    p = Portfolio(name=f"F-{uuid.uuid4().hex[:8]}", in_totals=True, broker_link_id=link.id)
    db_session.add(p)
    await db_session.flush()

    def order(source, **kw):
        return Order(portfolio_id=p.id, symbol=sym, side=OrderSide.sell, type=OrderType.market, qty=D(1),
                     status=OrderStatus.filled, source=source, broker_link_id=link.id,
                     broker_sent_at=T + timedelta(seconds=1), **kw)
    system, agent, rule = order("system"), order("agent"), order("system", client_order_id="smt-auto-1")
    db_session.add_all([system, agent, rule])
    await db_session.flush()
    events = {e["id"]: e for e in await flow_events(db_session, after=None, limit=500,
                                                    now=T + timedelta(seconds=5))}
    assert events[f"order:{system.id}:sent"]["path"] == ["sorv", "eng", "sync", "broker:alpaca_paper"]
    assert events[f"order:{system.id}:sent"]["who"] == "sorv"
    assert events[f"order:{agent.id}:sent"]["path"] == ["eng", "sync", "broker:alpaca_paper"]
    assert events[f"order:{rule.id}:sent"]["path"] == ["eng", "sync", "broker:alpaca_paper"]


class _NoDb:
    """A session with no rows: only the per-minute totals."""

    async def execute(self, *a, **kw):
        class _R:
            def all(self):
                return []
        return _R()
