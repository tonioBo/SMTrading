"""Loop watch: a thread that notices when the worker's event loop stops turning and logs the code
that holds it (the loop thread's stack), once per stall.

Synchronous work inside a coroutine stops every other job of the worker; Redis reads then fail
on their 5-second socket timeout (the Sestante «raccolta», 06/12 night). The log names the culprit,
which then goes to a thread (`asyncio.to_thread`)."""

import asyncio
import logging
import sys
import threading
import time
import traceback

log = logging.getLogger(__name__)

THRESHOLD_S = 2.0
TICK_S = 0.5


class LoopWatch:
    def __init__(self, loop: asyncio.AbstractEventLoop, *, threshold_s: float = THRESHOLD_S,
                 tick_s: float = TICK_S) -> None:
        self._loop, self._threshold, self._tick = loop, threshold_s, tick_s
        self._beat = time.monotonic()
        self._loop_thread = threading.get_ident()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._handle: asyncio.TimerHandle | None = None

    def _on_beat(self) -> None:
        self._beat = time.monotonic()
        if not self._stop.is_set():
            self._handle = self._loop.call_later(self._tick, self._on_beat)

    def start(self) -> None:
        self._loop_thread = threading.get_ident()
        self._on_beat()
        self._thread = threading.Thread(target=self._watch, name="loop-watch", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._handle is not None:
            self._handle.cancel()
        if self._thread is not None:
            self._thread.join(timeout=2)

    def _watch(self) -> None:
        reported = None  # the beat already reported: one line per stall
        while not self._stop.wait(self._tick):
            beat = self._beat
            held = time.monotonic() - beat
            if held < self._threshold or beat == reported:
                continue
            reported = beat
            frame = sys._current_frames().get(self._loop_thread)
            stack = "".join(traceback.format_stack(frame)[-12:]) if frame is not None else "(no stack)"
            log.warning("event loop held for %.1f s by:\n%s", held, stack)
