"""Review 15/12: the loops that move real money report a pass (`job_tick`) to «Salute del sistema», so a stalled one
turns it red (admin.system_health.CRITICAL_JOBS). The loops with an advisory lock (live monitor, broker sync, Telegram
sender) are covered in tests/integration/test_money_loops_tick.py."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from smtrading.engine.processor import OrderProcessor
from smtrading.marketdata.streaming import StreamManager
from smtrading.reconciliation.job import ReconciliationJob
from smtrading.telegram.planner import TelegramPlanner
from smtrading.watch.evaluator import AlertEvaluator
from smtrading.worker import jobstate


class Recorder:
    def __init__(self) -> None:
        self.ticks: list[str] = []

    async def tick(self, name, info=None):
        self.ticks.append(name)


async def _run_bound(name: str, coro_factory, rec: Recorder, *, until: int = 2, timeout: float = 2.0) -> None:
    """Runs `coro_factory()` as the supervised job `name` until `until` passes were reported."""

    async def job():
        jobstate.bind(rec, name)
        await coro_factory()

    task = asyncio.create_task(job())
    try:
        for _ in range(int(timeout / 0.01)):
            if rec.ticks.count(name) >= until:
                break
            await asyncio.sleep(0.01)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


async def test_reconciliation_job_reports_every_pass_even_when_a_pass_fails():
    rec = Recorder()
    job = ReconciliationJob(None, None, None, tick_s=0.01)
    calls = 0

    async def tick():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("db down")
        return False

    job.tick = tick
    await _run_bound("broker reconciliation", job.run, rec)
    assert rec.ticks.count("broker reconciliation") >= 2


async def test_telegram_planner_reports_every_batch():
    rec = Recorder()
    planner = TelegramPlanner(None, interval_s=0.01, tz="Europe/Rome")

    async def tick():
        return 0

    planner.tick = tick
    await _run_bound("telegram planner", planner.run, rec)
    assert rec.ticks.count("telegram planner") >= 2


async def test_stream_manager_reports_its_reconcile_passes():
    rec = Recorder()
    sm = StreamManager(None, None, None, reconcile_every_s=0.01, poll_every_s=0.01)

    async def noop():
        return None

    sm.reconcile, sm.poll, sm._stop, sm._release = noop, noop, lambda _s: noop(), noop
    await _run_bound("stream manager", sm.run, rec)
    assert rec.ticks.count("stream manager") >= 2


async def test_order_processor_reports_its_sweeps_only():
    """The sweep reports the pass; the tick-driven evaluation is not touched (it may legitimately wait for ticks)."""
    rec = Recorder()
    p = OrderProcessor(None, None, None, sweep_every_s=0.01)
    swept = 0

    async def sweep():
        nonlocal swept
        swept += 1

    p.sweep = sweep
    await _run_bound("order processor", p._sweep_loop, rec)
    assert rec.ticks.count("order processor") >= 2 and swept >= 2


async def test_order_processor_stops_reporting_while_an_evaluation_hangs():
    """A tick evaluation stuck longer than STUCK_S: the sweeps go on, but no pass is reported, so «Salute del
    sistema» sees the processor stalled."""
    from smtrading.engine import processor as proc

    rec = Recorder()
    now = datetime(2026, 12, 15, 15, 0, tzinfo=UTC)
    p = OrderProcessor(None, None, None, sweep_every_s=0.01, clock=lambda: now)

    async def sweep():
        return None

    p.sweep = sweep
    p._drain_started = now - timedelta(seconds=proc.DRAIN_STUCK_S + 1)
    await _run_bound("order processor", p._sweep_loop, rec, until=1, timeout=0.2)
    assert rec.ticks == []
    p._drain_started = None
    await _run_bound("order processor", p._sweep_loop, rec, until=1)
    assert rec.ticks


async def test_alert_evaluator_reports_its_sweeps():
    rec = Recorder()
    ev = AlertEvaluator(None, None, None, sweep_every_s=0.01)

    async def sweep():
        return None

    ev.sweep = sweep
    await _run_bound("alert evaluator", ev._sweep_loop, rec)
    assert rec.ticks.count("alert evaluator") >= 2
