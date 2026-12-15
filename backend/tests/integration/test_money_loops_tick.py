"""Review 15/12: the loops on an advisory lock (live monitor, broker sync, Telegram sender) report a pass to «Salute
del sistema» while they hold the lock, and none while another process holds it (so a stuck holder shows them
stalled). Their work is stubbed: only the loop is under test."""

import asyncio

import pytest
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.brokers import sync as sync_module
from smtrading.brokers.live import monitor as monitor_module
from smtrading.brokers.live.monitor import LiveMonitor
from smtrading.brokers.sync import BrokerSync
from smtrading.common.db import make_engine
from smtrading.telegram import sender as sender_module
from smtrading.telegram.sender import OutboxSender
from smtrading.worker import jobstate


class Recorder:
    def __init__(self) -> None:
        self.ticks: list[str] = []

    async def tick(self, name, info=None):
        self.ticks.append(name)


@pytest.fixture
async def maker(fresh_db):
    engine = make_engine(fresh_db)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture
async def redis(redis_url):
    r = Redis.from_url(redis_url)
    yield r
    await r.aclose()


async def _short_sleep(_s):
    await asyncio.sleep(0.01)


async def _noop(*_a, **_k):
    return 0


def _loops(maker, redis):
    mon = LiveMonitor(maker, sleep=_short_sleep)
    mon.tick = _noop
    bs = BrokerSync(maker, redis, None, None, interval_s=0.02)
    bs.tick = _noop
    snd = OutboxSender(maker, None, sleep=_short_sleep, interval_s=0.01, tz="Europe/Rome")
    snd.tick = _noop
    return [("live monitor", mon, monitor_module.ADVISORY_LOCK_KEY),
            ("broker sync", bs, sync_module.ADVISORY_LOCK_KEY),
            ("telegram sender", snd, sender_module.ADVISORY_LOCK_KEY)]


async def _run(name, loop_obj, rec, seconds):
    async def job():
        jobstate.bind(rec, name)
        await loop_obj.run()

    task = asyncio.create_task(job())
    await asyncio.sleep(seconds)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_locked_loops_report_their_passes(maker, redis):
    for name, obj, _key in _loops(maker, redis):
        rec = Recorder()
        await _run(name, obj, rec, 0.5)
        assert rec.ticks.count(name) >= 2, name


async def test_no_pass_reported_while_another_process_holds_the_lock(maker, redis, fresh_db):
    engine = make_engine(fresh_db)
    try:
        for name, obj, key in _loops(maker, redis):
            async with engine.connect() as conn:
                await conn.execute(text("select pg_advisory_lock(:k)"), {"k": key})
                await conn.commit()
                rec = Recorder()
                await _run(name, obj, rec, 0.3)
                assert rec.ticks == [], name
                await conn.execute(text("select pg_advisory_unlock(:k)"), {"k": key})
                await conn.commit()
    finally:
        await engine.dispose()
