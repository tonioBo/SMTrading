"""«Storico» send_day: the rows are turned into JSON Lines off the event loop, with the same bytes on the wire."""

import asyncio
import json
import threading
import time
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import httpx

from smtrading.storico import neurograph as ng

DAY = date(2026, 11, 30)
URL = "http://ng.test/api/dati/smtrading"


def _rows(n: int) -> list[SimpleNamespace]:
    t0 = datetime(2026, 11, 30, 14, 30, tzinfo=UTC)
    return [SimpleNamespace(symbol=f"S{i % 7}", ts=t0 + timedelta(seconds=i), open=Decimal("1.10"),
                            high=Decimal("2.5"), low=Decimal("0.50"), close=Decimal(f"1.{i}"), volume=Decimal(i),
                            provider="alpaca àè") for i in range(n)]


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def partitions(self, size):
        async def gen():
            for i in range(0, len(self._rows), size):
                yield self._rows[i:i + size]
        return gen()

    def __aiter__(self):
        async def gen():
            for r in self._rows:
                yield r
        return gen()


class _Session:
    def __init__(self, rows):
        self._rows = rows

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def stream(self, *a, **k):
        return _Result(self._rows)

    async def execute(self, *a, **k):  # the minute read's SET LOCAL and the partitions' list
        return []

    async def scalars(self, *a, **k):  # the symbols of the day's partition
        return []


def _sm(rows):
    return lambda: _Session(rows)


class _Fake:
    def __init__(self):
        self.requests: list[httpx.Request] = []

    def __call__(self, request):
        self.requests.append(request)
        return httpx.Response(201, json={"esito": "ok"})


def _old_parts(tipo, rows, part_bytes):
    """The per-row encoding before the thread (the reference): the bodies and row counts of the parts."""
    parts, lines, size = [], [], 0
    for r in rows:
        line = json.dumps(ng.row_of(tipo, r), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if lines and size + 1 + len(line) > part_bytes:
            parts.append((b"\n".join(lines), len(lines)))
            lines, size = [], 0
        lines.append(line)
        size += len(line) + (1 if len(lines) > 1 else 0)
    parts.append((b"\n".join(lines), len(lines)))
    return parts


async def _send(rows, part_bytes, monkeypatch, fetch=None):
    if fetch is not None:
        monkeypatch.setattr(ng, "FETCH", fetch)
    fake = _Fake()
    async with httpx.AsyncClient(transport=httpx.MockTransport(fake)) as http:
        r = await ng.send_day(_sm(rows), http, URL, "k", "1m", DAY, 4, part_bytes=part_bytes)
    return r, fake.requests


def test_encode_batch_is_the_per_row_encoding():
    rows = _rows(50)
    assert ng.encode_batch("1m", rows) == [
        json.dumps(ng.row_of("1m", r), ensure_ascii=False, separators=(",", ":")).encode("utf-8") for r in rows]


async def test_same_bytes_parts_and_counts_as_before(monkeypatch):
    rows = _rows(1000)
    for part_bytes in (300, 5000, 10**9):
        r, reqs = await _send(rows, part_bytes, monkeypatch, fetch=37)
        assert [(q.content, int(q.headers["X-SMT-Rows"])) for q in reqs] == _old_parts("1m", rows, part_bytes)
        assert [q.headers["X-SMT-Parte"] for q in reqs] == [str(i) for i in range(1, len(reqs) + 1)]
        assert [q.headers.get("X-SMT-Ultima") for q in reqs] == [None] * (len(reqs) - 1) + ["1"]
        assert r.status == "confirmed" and r.rows == 1000


async def test_empty_day_one_empty_part(monkeypatch):
    r, reqs = await _send([], 300, monkeypatch)
    assert len(reqs) == 1 and reqs[0].content == b"" and reqs[0].headers["X-SMT-Rows"] == "0" and r.rows == 0


async def test_encoding_runs_off_the_loop_and_the_loop_keeps_ticking(monkeypatch):
    loop_thread = threading.get_ident()
    threads: list[int] = []
    real = ng.encode_batch

    def slow(tipo, rows):
        threads.append(threading.get_ident())
        time.sleep(0.15)  # a batch that takes long to encode
        return real(tipo, rows)

    monkeypatch.setattr(ng, "encode_batch", slow)
    ticks = 0
    done = asyncio.Event()

    async def ticker():
        nonlocal ticks
        while not done.is_set():
            ticks += 1
            await asyncio.sleep(0.01)

    task = asyncio.create_task(ticker())
    r, _ = await _send(_rows(100), 10**9, monkeypatch, fetch=25)
    done.set()
    await task
    assert r.rows == 100 and len(threads) == 4
    assert loop_thread not in threads
    assert ticks >= 20  # 0.6 s of encoding, the loop free all along
