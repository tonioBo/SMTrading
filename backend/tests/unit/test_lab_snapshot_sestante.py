"""The nightly Sestante snapshot for the lab (`lab.snapshot`, step «sestante»): off by default, one call at a time,
errors stored and the night going on, stopped after MAX_ERRORS_IN_ROW. Fake store, tool caller and clock; the real
HTTP calls are in tests/integration/test_lab_snapshot_store.py (respx)."""

import asyncio
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.lab import snapshot
from smtrading.marketdata.types import Bar

DAY = date(2026, 12, 8)
NIGHT = datetime(2026, 12, 8, 22, 50, tzinfo=UTC)  # 23:50 Rome


def _bars(n: int) -> list[Bar]:
    start = datetime(2024, 1, 1, tzinfo=UTC)
    return [Bar(start + timedelta(days=i), Decimal(1), Decimal(2), Decimal("0.5"), Decimal("1.5"), Decimal(10))
            for i in range(n)]


class FakeStore:
    def __init__(self, symbols, *, on=True, bars=600, written=None):
        self.on = on
        self.symbols = symbols
        self.n_bars = bars
        self.rows: dict[tuple[str, str], dict] = {k: {} for k in (written or [])}
        self.claimed: set[str] = set()
        self.fund_rows: set[str] = set()

    async def sestante_on(self):
        return self.on

    async def month_set(self, month):
        assert month == "2026-12"
        return list(self.symbols)

    async def daily_bars(self, symbol, day, n):
        return _bars(self.n_bars if isinstance(self.n_bars, int) else self.n_bars[symbol])[-n:]

    async def sestante_done(self, day):
        return set(self.rows)

    async def write_sestante(self, row):
        self.rows[(row["symbol"], row["tool"])] = row

    async def is_done(self, key):
        return key in self.claimed

    async def mark_done(self, key):
        self.claimed.add(key)

    # the fundamentals step of the same job (independent)
    async def stocks(self, asset_classes):
        return []

    async def fundamentals_done(self, day):
        return set()

    async def write_fundamentals(self, row):
        self.fund_rows.add(row["symbol"])


class Clock:
    def __init__(self, at=NIGHT):
        self.at = at

    def __call__(self):
        self.at += timedelta(seconds=1)
        return self.at


class Caller:
    def __init__(self, fail=None):
        self.calls: list[tuple[str, str, int]] = []
        self.fail = fail or (lambda tool, sym: False)

    async def __call__(self, tool, symbol, bars):
        self.calls.append((tool, symbol, len(bars)))
        if self.fail(tool, symbol):
            raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE, "Sestante did not answer: HTTPStatusError")
        return {"symbol": symbol, "tool": tool, "as_of": datetime(2026, 12, 8, tzinfo=UTC)}


async def _no_sleep(_s):
    return None


async def test_sestante_off_makes_no_call():
    store, caller = FakeStore(["AAPL"], on=False), Caller()
    out = await snapshot.snapshot_sestante(store, DAY, Clock(), call_tool=caller, sleep=_no_sleep)
    assert out == {"esito": "spenta"}
    assert caller.calls == [] and store.rows == {}
    assert store.claimed == set()  # switched on later the same night: it still runs


async def test_three_tools_per_symbol_with_answered_at():
    store, caller = FakeStore(["AAPL", "MSFT"]), Caller()
    waits: list[float] = []

    async def sleep(s):
        waits.append(s)

    out = await snapshot.snapshot_sestante(store, DAY, Clock(), call_tool=caller, sleep=sleep)
    assert out == {"ok": 6, "errore": 0, "finito": True, "fermato": False}
    assert [(t, s) for t, s, _ in caller.calls] == [(t, s) for s in ("AAPL", "MSFT") for t in snapshot.TOOLS]
    assert {n for t, _, n in caller.calls if t == "trend"} == {500}
    assert {n for t, _, n in caller.calls if t != "trend"} == {600}
    row = store.rows[("AAPL", "regime")]
    assert row["status"] == "ok" and row["answered_at"] > row["asked_at"] and row["day"] == DAY
    assert row["answer"]["as_of"] == "2026-12-08T00:00:00+00:00"  # JSON-able
    assert waits == [snapshot.SESTANTE_GAP_S] * 6


async def test_sestante_error_is_stored_and_night_continues():
    store = FakeStore(["AAPL", "MSFT"])
    caller = Caller(fail=lambda tool, sym: (tool, sym) == ("regime", "AAPL"))
    out = await snapshot.snapshot_sestante(store, DAY, Clock(), call_tool=caller, sleep=_no_sleep)
    assert out["ok"] == 5 and out["errore"] == 1 and out["fermato"] is False
    row = store.rows[("AAPL", "regime")]
    assert row["status"] == "errore" and row["answered_at"] is None and "Sestante did not answer" in row["message"]
    assert ("forecast", "MSFT", 600) in caller.calls


async def test_stops_after_twenty_errors_in_a_row():
    store, caller = FakeStore([f"S{i:03d}" for i in range(50)]), Caller(fail=lambda tool, sym: True)
    out = await snapshot.snapshot_sestante(store, DAY, Clock(), call_tool=caller, sleep=_no_sleep)
    assert len(caller.calls) == snapshot.MAX_ERRORS_IN_ROW
    assert out["fermato"] is True and out["errore"] == snapshot.MAX_ERRORS_IN_ROW


async def test_resume_skips_rows_already_written():
    store, caller = FakeStore(["AAPL", "MSFT"], written=[("AAPL", t) for t in snapshot.TOOLS] + [("MSFT", "forecast")]), Caller()
    out = await snapshot.snapshot_sestante(store, DAY, Clock(), call_tool=caller, sleep=_no_sleep)
    assert [(t, s) for t, s, _ in caller.calls] == [("regime", "MSFT"), ("trend", "MSFT")]
    assert out["ok"] == 2


async def test_short_history_is_an_error_row_without_a_call():
    store, caller = FakeStore(["NEW", "AAPL"], bars={"NEW": 150, "AAPL": 600}), Caller()
    out = await snapshot.snapshot_sestante(store, DAY, Clock(), call_tool=caller, sleep=_no_sleep)
    assert {s for _, s, _ in caller.calls} == {"AAPL", "NEW"}  # 150 bars: forecast and regime yes, trend no
    assert ("trend", "NEW", 150) not in caller.calls
    assert store.rows[("NEW", "trend")]["status"] == "errore"
    assert "barre" in store.rows[("NEW", "trend")]["message"]
    assert out["errore"] == 1 and out["fermato"] is False


async def test_stops_at_the_end_of_the_window():
    store, caller = FakeStore(["AAPL", "MSFT"]), Caller()
    out = await snapshot.snapshot_sestante(store, DAY, Clock(datetime(2026, 12, 9, 3, 59, 57, tzinfo=UTC)),
                                           call_tool=caller, sleep=_no_sleep)
    assert out["finito"] is False and len(caller.calls) < 6


async def test_job_runs_both_steps_and_one_failing_never_blocks_the_other():
    store = FakeStore(["AAPL"])

    async def broken(tool, symbol, bars):
        raise RuntimeError("boom")

    class Router:
        async def get_fundamentals(self, symbol, *, background=False):
            raise AssertionError("no stocks in the fake")

    job = snapshot.LabSnapshotJob(None, Router(), None, clock=Clock(), store=store, sleep=_no_sleep,
                                  call_tool=broken)
    out = await job.tick()
    assert out["fondamentali"]["ok"] == 0 and f"{DAY.isoformat()}:fondamentali" in store.claimed
    assert out["sestante"]["errore"] == 3  # stored as errors, the night went on


async def test_job_sestante_step_once_per_night_and_stopped_night_not_retried():
    store, caller = FakeStore(["AAPL"]), Caller(fail=lambda tool, sym: True)
    clock = Clock()
    job = snapshot.LabSnapshotJob(None, None, None, clock=clock, store=store, sleep=_no_sleep, call_tool=caller)
    await job.tick()
    assert f"{DAY.isoformat()}:sestante" in store.claimed
    calls = len(caller.calls)
    await job.tick()
    assert len(caller.calls) == calls


async def test_sestante_off_in_the_job_says_so():
    store, caller = FakeStore(["AAPL"], on=False), Caller()
    job = snapshot.LabSnapshotJob(None, None, None, clock=Clock(), store=store, sleep=_no_sleep, call_tool=caller)
    out = await job.tick()
    assert out["sestante"] == {"esito": "spenta"} and caller.calls == []


def test_constants():
    assert snapshot.SESTANTE_N == 300 and snapshot.TOOLS == ("forecast", "regime", "trend")
    assert snapshot.SESTANTE_GAP_S == 1.0 and snapshot.MAX_ERRORS_IN_ROW == 20
    assert asyncio.iscoroutinefunction(snapshot.snapshot_sestante)
