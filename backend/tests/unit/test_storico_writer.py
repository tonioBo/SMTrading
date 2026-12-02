"""«Storico dei prezzi»: the writers never slow nor break the price path."""

import asyncio
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from smtrading.marketdata.types import Bar, Quote
from smtrading.storico import runtime, writer
from smtrading.storico.writer import BarWriter, TickWriter

T0 = datetime(2026, 12, 2, 15, 0, tzinfo=UTC)


def q(sym="AAPL", last="100", ts=T0, suspect=None, bid="99.9", ask="100.1"):
    return Quote(sym, Decimal(bid) if bid else None, Decimal(ask) if ask else None,
                 Decimal(last) if last else None, ts, "alpaca", suspect)


class FakeSession:
    def __init__(self, log, fail):
        self.log, self.fail = log, fail

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def execute(self, stmt, params=None):
        if self.fail:
            raise RuntimeError("database down")
        self.log.append((str(stmt), params))

        class R:
            rowcount = len(params["symbol"]) if params and "symbol" in params else 1

            def all(self):
                return []
        return R()

    async def commit(self):
        pass


def fake_sm(fail=False):
    log: list = []
    return (lambda: FakeSession(log, fail)), log


async def test_duplicates_and_suspects_are_not_kept():
    sm, log = fake_sm()
    w = TickWriter(sm, flush_s=0.01)
    w.offer(q())
    w.offer(q(ts=T0 + timedelta(seconds=5)))  # same prices: not kept
    w.offer(q(last="100.2"))
    w.offer(q(last="101", suspect="jump"))
    w.offer(q(sym="MSFT"))
    w.offer(q(last=None, bid=None, ask=None))
    assert w.queued() == 3 and w.deduped == 1
    assert await w.flush() == 3
    _, params = log[0]
    assert params["symbol"] == ["AAPL", "AAPL", "MSFT"]
    assert params["last"] == [Decimal(100), Decimal("100.2"), Decimal(100)]
    assert w.queued() == 0


async def test_full_queue_drops_the_oldest(caplog):
    sm, log = fake_sm()
    w = TickWriter(sm, max_queue=3, flush_s=10)
    for i in range(5):
        w.offer(q(last=str(100 + i)))
    assert w.queued() == 3 and w.dropped == 2
    await w.flush()
    assert log[0][1]["last"] == [Decimal(102), Decimal(103), Decimal(104)]
    assert "tick queue full" in caplog.text
    await w.close()


async def test_database_errors_are_swallowed_and_counted():
    sm, _ = fake_sm(fail=True)
    w = TickWriter(sm, flush_s=0.01, batch=2)
    for i in range(3):
        w.offer(q(last=str(100 + i)))
    assert await w.flush() == 0
    assert w.errors == 2 and w.queued() == 0  # dropped, never retried


async def test_background_task_writes_and_stops():
    sm, log = fake_sm()
    w = TickWriter(sm, flush_s=0.01)
    w.offer(q())
    await asyncio.sleep(0.05)
    assert len(log) == 1 and not w.pending()
    assert w._task is not None and w._task.done()
    w.offer(q(last="1"))  # started again
    await asyncio.sleep(0.05)
    assert len(log) == 2


def test_offer_without_a_loop_keeps_the_row():
    sm, _ = fake_sm()
    w = TickWriter(sm)
    w.offer(q())
    assert w.queued() == 1


async def test_bar_writer_batches_and_coverage():
    sm, log = fake_sm()
    w = BarWriter(sm, flush_s=10)
    b = Bar(T0, Decimal(1), Decimal(2), Decimal(1), Decimal(2), Decimal(10))
    w.offer("AAPL", "1m", "alpaca", [b], (T0, T0 + timedelta(minutes=1)))
    w.offer("AAPL", "1d", "yahoo", [b])
    w.offer("AAPL", "5m", "yahoo", [b])  # not a stored kind
    assert w.queued() == 2
    assert await w.flush() == 2
    sql = " ".join(s for s, _ in log)
    assert "INSERT INTO bars_1m" in sql and "INSERT INTO bars_1d" in sql and "price_coverage" in sql
    await w.close()


async def test_runtime_off_by_default_and_by_setting():
    assert not runtime.active()
    runtime.offer_quote(q())  # a no-op
    runtime.offer_bars("AAPL", "1m", "x", [])

    class Off:
        storico_prezzi = False
    assert runtime.install(object(), settings=Off()) is None and not runtime.active()
    sm, _ = fake_sm()

    class On:
        storico_prezzi = True
    rt = runtime.install(sm, settings=On(), process="test")
    try:
        assert runtime.active() and runtime.current() is rt
        runtime.offer_quote(q())
        assert rt.ticks.queued() == 1
        assert rt.stats()["processo"] == "test"
    finally:
        await runtime.uninstall()
    assert not runtime.active() and rt.ticks.queued() == 0


@pytest.mark.parametrize("n", [50_000])
def test_offer_costs_microseconds(n):
    """The cost on the price path: one offer, with a queue that never flushes (no loop)."""
    sm, _ = fake_sm()
    w = TickWriter(sm, max_queue=n * 2)
    quotes = [q(last=str(100 + i % 7 + i / 1000)) for i in range(n)]
    t = time.perf_counter()
    for x in quotes:
        w.offer(x)
    per = (time.perf_counter() - t) / n
    print(f"offer: {per * 1e6:.2f} µs")
    assert per < 50e-6


async def test_row_counter_tolerates_redis_errors():
    class Bad:
        async def hincrby(self, *a):
            raise ConnectionError

    await writer.count_rows(Bad(), "ticks", 3)
    await writer.count_rows(None, "ticks", 3)
