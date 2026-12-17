"""Guasto 16/12 22:10: Redis restarted under a running worker; the order processor and the alert evaluator stopped for
good (state «running», no pass, nothing logged) until the worker was restarted by hand.

Their tick listener (`pubsub.listen()`, a TaskGroup child) fails when Redis closes the connection and the reconnect
is refused; the job's TaskGroup then leaves a cancel request on the task that runs it (Python 3.12) and `supervise`
took it for the worker stopping. Here the real jobs run under `supervise` against a real Redis; the reconnect is
refused by turning on a password for a moment while their pub/sub connections are killed. Both jobs must be recorded
as crashed, restarted, and pass again."""

import asyncio
import time

import pytest
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.common.db import make_engine
from smtrading.engine.processor import OrderProcessor
from smtrading.engine.quotesource import FakeQuoteSource
from smtrading.watch.evaluator import AlertEvaluator
from smtrading.worker import main as worker
from smtrading.worker.jobstate import JobRecorder

JOBS = ("order processor", "alert evaluator")


async def _until(predicate, timeout_s: float, what: str) -> None:
    deadline = time.monotonic() + timeout_s
    while not predicate():
        if time.monotonic() > deadline:
            pytest.fail(f"timed out waiting for {what}")
        await asyncio.sleep(0.05)


@pytest.fixture
async def maker(migrated_db):
    engine = make_engine(migrated_db)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def test_money_loops_come_back_after_redis_drops_their_connection(maker, redis_url, monkeypatch):
    monkeypatch.setattr(worker, "RESTART_DELAY_S", 0.2)
    redis = Redis.from_url(redis_url)
    admin = Redis.from_url(redis_url)
    await admin.ping()  # connected before the password: it stays allowed
    recorder = JobRecorder(redis)
    qs = FakeQuoteSource()
    tasks = [
        asyncio.create_task(worker.supervise(
            "order processor", lambda: OrderProcessor(maker, redis, qs).run(), recorder,
            stall_s=worker.MONEY_LOOP_STALL_S)),  # as run() starts them (revisione 17/12)
        asyncio.create_task(worker.supervise(
            "alert evaluator", lambda: AlertEvaluator(maker, redis, qs).run(), recorder,
            stall_s=worker.MONEY_LOOP_STALL_S)),
    ]
    jobs = recorder._jobs
    try:
        await _until(lambda: all(jobs.get(n, {}).get("last_tick_at") for n in JOBS), 20, "first passes")
        try:
            await admin.config_set("requirepass", "guasto-1612")
            killed = await admin.client_kill_filter(_type="pubsub")
            assert killed >= 2  # one listener each
            await _until(lambda: all(jobs[n]["crashes"] >= 1 for n in JOBS), 20, "both crashes recorded")
        finally:
            await admin.config_set("requirepass", "")
        crashed_at = {n: jobs[n]["last_crash_at"] for n in JOBS}
        await _until(lambda: all((jobs[n]["last_tick_at"] or 0) > crashed_at[n] for n in JOBS), 20,
                     "passes after the restart")
        assert not any(t.done() for t in tasks)  # supervise still running both
        assert all(jobs[n]["state"] == "running" for n in JOBS)
        # and the new listeners are subscribed again (one pub/sub connection each, on `ticks:*`)
        for _ in range(100):
            if len(await admin.client_list(_type="pubsub")) >= 2:
                break
            await asyncio.sleep(0.05)
        listeners = await admin.client_list(_type="pubsub")
        assert len(listeners) >= 2 and all(int(c["psub"]) == 1 for c in listeners)
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.wait(tasks, timeout=5)
        assert all(t.done() for t in tasks)
        await redis.aclose()
        await admin.aclose()
