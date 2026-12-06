"""The worker's loop watch: a stall of the event loop is logged with the code that holds it."""

import asyncio
import logging
import time

from smtrading.worker.loopwatch import LoopWatch


def _hold_the_loop(seconds: float) -> None:
    time.sleep(seconds)  # synchronous work inside the event loop


async def test_a_stall_is_logged_with_the_code_that_holds_the_loop(caplog):
    caplog.set_level(logging.WARNING, logger="smtrading.worker.loopwatch")
    watch = LoopWatch(asyncio.get_running_loop(), threshold_s=0.2, tick_s=0.05)
    watch.start()
    try:
        await asyncio.sleep(0.15)
        _hold_the_loop(0.6)
        await asyncio.sleep(0.15)
    finally:
        watch.stop()
    [record] = [r for r in caplog.records if "event loop held" in r.getMessage()]
    assert "_hold_the_loop" in record.getMessage()


async def test_a_loop_that_keeps_turning_logs_nothing(caplog):
    caplog.set_level(logging.WARNING, logger="smtrading.worker.loopwatch")
    watch = LoopWatch(asyncio.get_running_loop(), threshold_s=0.2, tick_s=0.05)
    watch.start()
    try:
        for _ in range(10):
            await asyncio.sleep(0.05)
    finally:
        watch.stop()
    assert not [r for r in caplog.records if "event loop held" in r.getMessage()]
