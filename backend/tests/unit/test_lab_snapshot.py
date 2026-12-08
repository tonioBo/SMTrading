"""The nightly snapshot of the Yahoo fundamentals for the lab (`lab.snapshot`): fake store, router and clock."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.lab import snapshot
from smtrading.marketdata.types import Fundamentals

DAY = date(2026, 12, 8)  # a Tuesday


class FakeStore:
    def __init__(self, stocks: dict[str, list[str]], rows: dict[date, set[str]] | None = None):
        self.stocks_by_class = stocks
        self.rows: dict[date, dict[str, dict]] = {d: {s: {} for s in syms} for d, syms in (rows or {}).items()}
        self.claimed: set[str] = set()

    async def stocks(self, asset_classes):
        return sorted(s for c in asset_classes for s in self.stocks_by_class.get(c, []))

    async def fundamentals_done(self, day):
        return set(self.rows.get(day, {}))

    async def write_fundamentals(self, row):
        self.rows.setdefault(row["day"], {})[row["symbol"]] = row

    async def is_done(self, key):
        return key in self.claimed

    async def mark_done(self, key):
        self.claimed.add(key)


class FakeRouter:
    def __init__(self, fail: set[str] | None = None):
        self.asked: list[str] = []
        self.fail = fail or set()

    async def get_fundamentals(self, symbol, *, background=False, fresh=False, served=None):
        assert background is True  # the snapshot leaves the quotes their share of the bucket
        assert fresh is True  # never yesterday's answer from the router's 24 h cache
        if served is not None:
            served["provider"] = "finnhub" if symbol == "AAPL" else "yahoo"
        self.asked.append(symbol)
        if symbol in self.fail:
            raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE, "no provider available", {"errors": {"yahoo": "boom"}})
        return Fundamentals(symbol=symbol, name=None, sector=None, industry=None, market_cap=Decimal(1000),
                            pe=Decimal(20), eps=Decimal(2), dividend_yield=None, high_52w=Decimal(30),
                            low_52w=Decimal(10), currency="USD", extra={"beta": 1.1})


class Clock:
    def __init__(self, at: datetime):
        self.at = at

    def __call__(self) -> datetime:
        self.at += timedelta(seconds=1)
        return self.at


async def _no_sleep(_s):
    return None


STOCKS = {"us_equity": ["AAPL", "MSFT", "NVDA"], "eu_equity": ["SAP.DE"], "crypto": ["BTC-USD"]}


async def test_writes_one_row_per_stock_with_collected_at():
    store, router = FakeStore(STOCKS), FakeRouter()
    clock = Clock(datetime(2026, 12, 8, 22, 50, tzinfo=UTC))  # 23:50 Rome
    out = await snapshot.snapshot_fundamentals(store, router, DAY, clock, sleep=_no_sleep)
    assert out == {"ok": 4, "errore": 0, "finito": True}
    assert set(store.rows[DAY]) == {"AAPL", "MSFT", "NVDA", "SAP.DE"}  # US and EU stocks, never crypto
    row = store.rows[DAY]["AAPL"]
    assert row["collected_at"] > datetime(2026, 12, 8, 22, 50, tzinfo=UTC)
    assert row["provider"] == "finnhub" and row["pe"] == Decimal(20) and row["extra"] == {"beta": 1.1}
    assert store.rows[DAY]["SAP.DE"]["provider"] == "yahoo"  # who answered, per row


async def test_resumes_without_asking_twice():
    store, router = FakeStore(STOCKS, {DAY: {"AAPL", "MSFT"}}), FakeRouter()
    clock = Clock(datetime(2026, 12, 8, 22, 50, tzinfo=UTC))
    out = await snapshot.snapshot_fundamentals(store, router, DAY, clock, sleep=_no_sleep)
    assert router.asked == ["NVDA", "SAP.DE"]
    assert out["ok"] == 2


async def test_provider_error_skips_symbol_and_counts_it():
    store, router = FakeStore(STOCKS), FakeRouter(fail={"MSFT"})
    clock = Clock(datetime(2026, 12, 8, 22, 50, tzinfo=UTC))
    out = await snapshot.snapshot_fundamentals(store, router, DAY, clock, sleep=_no_sleep)
    assert out == {"ok": 3, "errore": 1, "finito": True}
    assert "MSFT" not in store.rows[DAY]


async def test_rate_limited_symbol_waits_and_is_asked_again():
    class Limited(FakeRouter):
        async def get_fundamentals(self, symbol, **kw):
            if symbol == "MSFT" and self.asked.count("MSFT") == 0:
                self.asked.append(symbol)
                raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE, "x", {"errors": {"yahoo": "rate_limited"}})
            return await super().get_fundamentals(symbol, **kw)

    waits: list[float] = []

    async def sleep(s):
        waits.append(s)

    store, router = FakeStore(STOCKS), Limited()
    out = await snapshot.snapshot_fundamentals(store, router, DAY, Clock(datetime(2026, 12, 8, 22, 50, tzinfo=UTC)),
                                               sleep=sleep)
    assert out["ok"] == 4 and router.asked.count("MSFT") == 2
    assert snapshot.RATE_WAIT_S in waits


async def test_stops_at_the_end_of_the_window():
    store, router = FakeStore(STOCKS), FakeRouter()
    clock = Clock(datetime(2026, 12, 9, 3, 59, 58, tzinfo=UTC))  # 04:59:58 Rome: one symbol, then 05:00
    out = await snapshot.snapshot_fundamentals(store, router, DAY, clock, sleep=_no_sleep)
    assert out["finito"] is False and len(router.asked) < 4


async def test_paces_provider_calls_but_not_cache_hits():
    waits: list[float] = []
    ticks = [0.0]

    async def sleep(s):
        waits.append(s)

    class Slow(FakeRouter):
        async def get_fundamentals(self, symbol, **kw):
            ticks[0] += 0.001 if symbol == "AAPL" else 0.3  # AAPL answered at once (a provider-side cache)
            return await super().get_fundamentals(symbol, **kw)

    await snapshot.snapshot_fundamentals(FakeStore(STOCKS), Slow(), DAY,
                                         Clock(datetime(2026, 12, 8, 22, 50, tzinfo=UTC)),
                                         sleep=sleep, timer=lambda: ticks[0])
    assert waits == [snapshot.YAHOO_GAP_S] * 3


async def test_runs_only_in_window_and_once_per_day():
    store, router = FakeStore(STOCKS), FakeRouter()
    clock = Clock(datetime(2026, 12, 8, 22, 30, tzinfo=UTC))  # 23:30 Rome
    job = snapshot.LabSnapshotJob(None, router, None, clock=clock, store=store, sleep=_no_sleep)
    assert await job.tick() is None
    assert router.asked == []
    clock.at = datetime(2026, 12, 8, 22, 50, tzinfo=UTC)  # 23:50 Rome
    out = await job.tick()
    assert out["fondamentali"]["ok"] == 4
    assert f"{DAY.isoformat()}:fondamentali" in store.claimed
    asked = len(router.asked)
    clock.at = datetime(2026, 12, 9, 1, 0, tzinfo=UTC)  # 02:00 Rome, same night
    await job.tick()
    assert len(router.asked) == asked


async def test_night_day_is_the_evening_date():
    rome_2am = datetime(2026, 12, 9, 1, 0, tzinfo=UTC)
    assert snapshot.night_day(rome_2am) == DAY
    assert snapshot.night_day(datetime(2026, 12, 8, 22, 50, tzinfo=UTC)) == DAY
    assert snapshot.in_window(datetime(2026, 12, 8, 22, 30, tzinfo=UTC)) is False
    assert snapshot.in_window(datetime(2026, 12, 9, 4, 0, tzinfo=UTC)) is False  # 05:00 Rome


async def test_weekend_nights_take_no_snapshot():
    store, router = FakeStore(STOCKS), FakeRouter()
    saturday_night = datetime(2026, 12, 12, 22, 50, tzinfo=UTC)
    job = snapshot.LabSnapshotJob(None, router, None, clock=Clock(saturday_night), store=store, sleep=_no_sleep)
    assert await job.tick() is None
    assert router.asked == []


async def test_unfinished_yesterday_is_resumed_first():
    yesterday = DAY - timedelta(days=1)
    store, router = FakeStore(STOCKS, {yesterday: {"AAPL"}}), FakeRouter()
    clock = Clock(datetime(2026, 12, 8, 22, 50, tzinfo=UTC))
    job = snapshot.LabSnapshotJob(None, router, None, clock=clock, store=store, sleep=_no_sleep)
    await job.tick()
    assert router.asked[:3] == ["MSFT", "NVDA", "SAP.DE"]
    assert set(store.rows[yesterday]) == {"AAPL", "MSFT", "NVDA", "SAP.DE"}
    assert {f"{yesterday.isoformat()}:fondamentali", f"{DAY.isoformat()}:fondamentali"} <= store.claimed


async def test_router_fundamentals_in_background_leave_the_reserve(monkeypatch):
    """`get_fundamentals(background=True)` reaches the provider call as a background one (BACKGROUND_RESERVE)."""
    from smtrading.marketdata import router as router_mod

    seen = {}

    async def fake_fetch(self, *args, background=False, fresh=False, served=None, **kwargs):
        seen["background"] = background
        seen["fresh"] = fresh
        return Fundamentals("AAPL", None, None, None, None, None, None, None, None, None, None)

    class _I:
        symbol, asset_class = "AAPL", "us_equity"

    async def fake_resolve(self, symbols):
        return {"AAPL": _I()}

    monkeypatch.setattr(router_mod.MarketDataRouter, "_fetch", fake_fetch)
    monkeypatch.setattr(router_mod.MarketDataRouter, "_resolve", fake_resolve)
    r = object.__new__(router_mod.MarketDataRouter)
    await r.get_fundamentals("AAPL", background=True)
    assert seen["background"] is True
    await r.get_fundamentals("AAPL")
    assert seen["background"] is False


async def test_router_fresh_read_skips_the_cache_and_says_who_answered(monkeypatch):
    """`fresh`: the cache is not read (it is still written), and `served` names the provider that answered."""
    import asyncio

    from smtrading.marketdata import router as router_mod

    r = object.__new__(router_mod.MarketDataRouter)
    r._inflight = {}
    reads, writes = [], []

    async def cache_read(key):
        reads.append(key)
        return "cached"

    async def cache_write(key, text, ttl):
        writes.append(text)

    class Slot:
        name = "yahoo"

    async def plan(asset_class, capability):
        return [Slot()]

    async def attempt(slot, outcome, call, memo=None, **kw):
        return "fresh answer"

    monkeypatch.setattr(r, "_cache_read", cache_read, raising=False)
    monkeypatch.setattr(r, "_cache_write", cache_write, raising=False)
    monkeypatch.setattr(r, "_plan", plan, raising=False)
    monkeypatch.setattr(r, "_attempt", attempt, raising=False)
    monkeypatch.setattr(r, "_tee", lambda *a: None, raising=False)
    outcome = router_mod._Outcome()
    served: dict = {}
    got = await r._fetch(router_mod.Capability.fundamentals, router_mod.AssetClass.us_equity, {"symbol": "X"}, 60,
                         None, str, str, outcome, fresh=True, served=served)
    assert got == "fresh answer" and reads == [] and writes == ["fresh answer"] and served == {"provider": "yahoo"}
    served = {}
    got = await r._fetch(router_mod.Capability.fundamentals, router_mod.AssetClass.us_equity, {"symbol": "X"}, 60,
                         None, str, str, outcome, served=served)
    assert got == "cached" and len(reads) == 1 and served == {"provider": "cache"}
    await asyncio.sleep(0)
