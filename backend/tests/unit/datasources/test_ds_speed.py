"""Cold reads fast (03/12/2026: a cold get_macro took 27.6 s and Paperclip dropped the
agent's connection): the requests of a snapshot run together (cold ≈ the slowest one, not
the sum), the tools cap the wait per answer («lento: riprova tra poco», the read going on in
the background to fill the cache), and the worker warms the caches before the routines."""

import asyncio
import time
from contextlib import asynccontextmanager
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
import pytest
from ds_fakes import MemRedis, fixture_text

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.datasources import base, ecb, eurostat, fred, gateway, kalshi, polymarket, warm
from smtrading.mcp import tools_datasources as td

DELAY = 0.3
ESTAT_FILES = {"prc_hicp_minr": "eurostat_hicp.json", "namq_10_gdp": "eurostat_gdp.json",
               "une_rt_m": "eurostat_unemployment.json"}
ECB_FILES = {"FM": "ecb_key_rates.csv", "EST": "ecb_estr.csv", "YC": "ecb_yield_curve.csv",
             "IRS": "ecb_long_rates.csv", "HICP": "ecb_hicp.csv"}


class Slow:
    """An async MockTransport handler answering after DELAY seconds; counts the requests
    in flight together."""

    def __init__(self, answer) -> None:
        self.answer = answer
        self.requests = 0
        self.in_flight = 0
        self.max_in_flight = 0

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests += 1
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            await asyncio.sleep(DELAY)
            return self.answer(request)
        finally:
            self.in_flight -= 1

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self))


def _ecb(request: httpx.Request) -> httpx.Response:
    flow = str(request.url).removeprefix(ecb.BASE_URL + "/").split("/")[0]
    return httpx.Response(200, text=fixture_text(ECB_FILES[flow]))


def _estat(request: httpx.Request) -> httpx.Response:
    ds = request.url.path.rsplit("/", 1)[1]
    return httpx.Response(200, text=fixture_text(ESTAT_FILES[ds]))


async def _timed(coro) -> tuple[object, float]:
    t0 = time.monotonic()
    out = await coro
    return out, time.monotonic() - t0


# ---- the snapshots read together ---------------------------------------------------------

async def test_ecb_cold_snapshot_takes_the_slowest_not_the_sum(monkeypatch):
    # the requests are spaced (the ECB firewall), but far less than one answer lasts
    monkeypatch.setattr(ecb, "MIN_INTERVAL_S", DELAY / 10)
    monkeypatch.setattr(ecb.Ecb, "_next_slot", 0.0)
    h = Slow(_ecb)
    out, took = await _timed(ecb.Ecb({}, h.client(), MemRedis()).snapshot())
    assert h.requests == len(ecb.GROUPS) == 5
    assert 1 < h.max_in_flight <= base.CONCURRENCY
    assert took < 2.5 * DELAY  # sequential: 5 × DELAY
    assert next(s for s in out if s["id"] == "ECB_DFR")["value"] == "2.50"


async def test_eurostat_cold_snapshot_together():
    h = Slow(_estat)
    out, took = await _timed(eurostat.Eurostat({}, h.client(), MemRedis()).snapshot())
    assert h.requests == 3 and h.max_in_flight == 3
    assert took < 2 * DELAY
    assert not any("error" in s for s in out if s["id"].startswith("HICP"))


async def test_fred_cold_snapshot_at_most_four_together():
    body = fixture_text("fred_observations_DGS10.json")
    h = Slow(lambda r: httpx.Response(200, text=body))
    src = fred.Fred({"api_key": "k" * 32}, h.client(), MemRedis())
    out, took = await _timed(src.snapshot())
    assert h.requests == len(fred.SERIES) == 11
    assert h.max_in_flight == base.CONCURRENCY
    assert took < 4.5 * DELAY  # ceil(11 / 4) = 3 rounds; sequential: 11 × DELAY
    assert [s["id"] for s in out] == [s.id for s in fred.SERIES]
    _, warm_took = await _timed(src.snapshot())
    assert h.requests == 11 and warm_took < DELAY  # cached


async def test_predictions_cold_read_together():
    h = Slow(lambda r: httpx.Response(200, json={"events": [], "cursor": ""}))
    _, took = await _timed(kalshi.Kalshi({}, h.client(), MemRedis()).markets("inflazione", 15))
    n = len(kalshi.TOPICS_SERIES["inflazione"])
    assert h.requests == n and (n == 1 or h.max_in_flight > 1)
    assert took < 2 * DELAY
    p = Slow(lambda r: httpx.Response(200, json=[] if "events" in str(r.url) else {"events": []}))
    await polymarket.Polymarket({}, p.client(), MemRedis()).markets("recessione", 15)
    reads = (len(polymarket.TOPICS_QUERIES["recessione"].tags)
             + len(polymarket.TOPICS_QUERIES["recessione"].searches))
    assert p.requests == reads and (reads == 1 or p.max_in_flight > 1)


async def test_failure_outcome_not_hidden_by_a_later_success():
    async def answer(request: httpx.Request) -> httpx.Response:
        if "/IRS/" in str(request.url):
            return httpx.Response(503, text="busy")  # fails first
        await asyncio.sleep(0.05)
        return _ecb(request)

    src = ecb.Ecb({}, httpx.AsyncClient(transport=httpx.MockTransport(answer)), None)
    await src.snapshot()
    assert src.outcome == (False, "HTTP 503")


# ---- the warm-up's refresh margin -----------------------------------------------------------

class TtlRedis(MemRedis):
    """MemRedis whose keys report `left` seconds to live."""

    def __init__(self, left: int) -> None:
        super().__init__()
        self.left = left

    def __getattribute__(self, name):
        if name == "ttl":
            async def ttl(key):
                return object.__getattribute__(self, "left")
            return ttl
        return object.__getattribute__(self, name)


async def test_refreshing_reads_again_what_is_about_to_expire():
    redis = TtlRedis(left=600)
    await base.cache_write(redis, "ds:x", [1], 3600)
    assert await base.cache_read(redis, "ds:x") == [1]
    with base.refreshing(900):
        assert await base.cache_read(redis, "ds:x") is None  # 10 min left < 15
    with base.refreshing(300):
        assert await base.cache_read(redis, "ds:x") == [1]  # 10 min left > 5
    assert await base.cache_read(redis, "ds:x") == [1]  # outside: never


# ---- the per-answer cap in the tools ---------------------------------------------------------

class FakeSource:
    def __init__(self, name: str, delays: dict[str, float], calls: list[str]) -> None:
        self.name, self.delays, self.calls = name, delays, calls

    async def snapshot(self):
        self.calls.append(self.name)
        await asyncio.sleep(self.delays.get(self.name, 0))
        return [{"id": f"{self.name}_X", "value": "1"}]


@pytest.fixture
def fake_sources(monkeypatch):
    delays: dict[str, float] = {}
    calls: list[str] = []
    off: set[str] = set()

    async def prepare(session, name):
        if name in off:
            raise gateway.unavailable(name, f"{name}: fonte disattivata", "disabled")
        return gateway.Prepared(name, 60, {})

    @asynccontextmanager
    async def use(prep, sessionmaker, redis):
        yield FakeSource(prep.name, delays, calls)

    monkeypatch.setattr(td, "prepare_source", prepare)
    monkeypatch.setattr(td, "use_source", use)
    monkeypatch.setattr(td, "_sessionmaker", lambda: None)
    monkeypatch.setattr(td, "SECTION_CAP_S", 0.3)
    td._background.clear()
    yield SimpleNamespace(delays=delays, calls=calls, off=off,
                          ctx=SimpleNamespace(session=None, redis=None))
    for t in list(td._background.values()):
        t.cancel()
    td._background.clear()


async def test_macro_slow_section_is_lento_and_the_others_answer(fake_sources):
    fake_sources.delays["eurostat"] = 1.0
    out, took = await _timed(td._macro(fake_sources.ctx, "euro"))
    assert took < 0.6  # the cap, not the slow source
    by = {s["source"]: s for s in out["sections"]}
    assert by["BCE"]["status"] == "ok" and by["BCE"]["series"][0]["id"] == "ecb_X"
    assert by["Eurostat"]["status"] == td.SLOW_STATUS == "lento: riprova tra poco"
    assert "riprova" in by["Eurostat"]["message"] and by["Eurostat"]["series"] == []
    # the slow read goes on in the background; a call meanwhile joins it, never repeats it
    assert "eurostat:snapshot" in td._background
    await td._macro(fake_sources.ctx, "euro")
    assert fake_sources.calls.count("eurostat") == 1
    await asyncio.sleep(1.0)
    assert td._background == {}  # done: forgotten, nothing left running
    fake_sources.delays["eurostat"] = 0  # the read filled the cache
    out = await td._macro(fake_sources.ctx, "euro")
    assert all(s["status"] == "ok" for s in out["sections"])


async def test_sections_read_together_within_one_cap(fake_sources):
    for name in ("fred", "ecb", "eurostat"):
        fake_sources.delays[name] = 0.2
    out, took = await _timed(td._macro(fake_sources.ctx, None))
    assert took < 0.45  # three × 0.2 s together, under one 0.3 s cap
    assert [s["status"] for s in out["sections"]] == ["ok", "ok", "ok"]


async def test_one_slow_source_alone_is_a_quick_error(fake_sources):
    fake_sources.delays["fred"] = 1.0
    with pytest.raises(SMTError) as e:
        await td._macro(fake_sources.ctx, "us")
    assert e.value.code == ErrorCode.PROVIDER_UNAVAILABLE
    assert e.value.details["reason"] == "slow" and "riprova tra poco" in e.value.message


async def test_disabled_source_still_disattivata(fake_sources):
    fake_sources.off.add("ecb")
    out = await td._macro(fake_sources.ctx, "euro")
    by = {s["source"]: s for s in out["sections"]}
    assert by["BCE"]["status"] == "disattivata" and by["Eurostat"]["status"] == "ok"


# ---- the worker's warm-up ----------------------------------------------------------------------

ROME = ZoneInfo("Europe/Rome")


def test_run_times_weekdays_before_the_hours_and_the_briefings():
    thu = datetime(2026, 12, 3, 12, 0, tzinfo=ROME)
    times = [t.strftime("%H:%M") for t in warm.run_times(thu)]
    assert times[0] == "06:55" and times[-1] == "21:55"
    assert {"07:55", "08:40", "08:55", "15:10", "14:55"} <= set(times)
    assert len(times) == 16 + 2
    assert warm.run_times(datetime(2026, 12, 5, 12, 0, tzinfo=ROME)) == []  # Saturday
    assert warm.next_run(datetime(2026, 12, 3, 8, 40, tzinfo=ROME)).strftime("%H:%M") == "08:55"
    fri_night = datetime(2026, 12, 4, 22, 0, tzinfo=ROME)
    assert warm.next_run(fri_night) == datetime(2026, 12, 7, 6, 55, tzinfo=ROME)


async def test_warm_once_reads_every_source_and_never_raises(monkeypatch, caplog):
    seen: list[tuple[str, int]] = []

    class Src:
        def __init__(self, name):
            self.name = name

        async def _rec(self):
            seen.append((self.name, base._refresh_below.get()))
            if self.name == "cboe":
                raise RuntimeError("boom")
            return {}

        snapshot = week = positions = _rec

        async def index(self, days):
            return await self._rec()

        async def vix(self, days):
            return await self._rec()

        async def markets(self, topic, limit):
            return await self._rec()

    @asynccontextmanager
    async def open_source(session, sessionmaker, redis, name):
        if name == "kalshi":
            raise gateway.unavailable(name, "Kalshi: fonte disattivata", "disabled")
        yield Src(name)

    @asynccontextmanager
    async def sessionmaker():
        yield None

    monkeypatch.setattr(warm, "open_source", open_source)
    w = warm.DataSourceWarmer(sessionmaker, None, tz="Europe/Rome")
    with caplog.at_level("INFO", logger=warm.__name__):
        out = await w.warm_once()
    names = {n for n, _ in seen}
    assert {"fred", "ecb", "eurostat", "forexfactory", "feargreed", "cftc", "cboe",
            "polymarket"} == names
    assert all(margin == warm.REFRESH_MARGIN_S for _, margin in seen)
    assert out["macro euro BCE"] == "ok" and out["VIX"] == "RuntimeError"
    assert out["previsioni fed Kalshi"] == "off"
    lines = [r.getMessage() for r in caplog.records if "warm-up" in r.getMessage()]
    assert len(lines) == 1 and "1 failed" in lines[0] and "VIX" in lines[0]
    assert base._refresh_below.get() == 0  # the margin ends with the run
