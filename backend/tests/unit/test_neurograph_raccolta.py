"""«Raccolta» for Neurograph (smtrading.neurograph.raccolta and raccolta_job) against an in-memory Redis with streams
and a fake Neurograph: the tee (off, on, exclusions, bounds, never raises, never blocks), the data sources' secrets,
the router hook, and the night job (grouping by UTC day, the request, deletion only once confirmed)."""

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from pydantic import SecretStr

from smtrading.common.errors import SMTError
from smtrading.marketdata.types import Timeframe
from smtrading.neurograph import raccolta, raccolta_job
from smtrading.neurograph.sender import SendResult


class StreamRedis:
    """get/set/incrby/decrby/expire/hincrby/hgetall and a stream (xadd/xrange/xdel/xlen) whose ids come from
    `clock_ms` (like Redis's own clock)."""

    def __init__(self, clock_ms=None):
        self.kv: dict = {}
        self.hashes: dict = {}
        self.streams: dict = {}
        self.clock_ms = clock_ms
        self.xadd_calls: list = []

    async def get(self, k):
        return self.kv.get(k)

    async def set(self, k, v, ex=None, nx=False):
        self.kv[k] = v
        return True

    async def incrby(self, k, n):
        self.kv[k] = int(self.kv.get(k, 0)) + n
        return self.kv[k]

    async def decrby(self, k, n):
        return await self.incrby(k, -n)

    async def expire(self, k, s):
        return True

    async def hincrby(self, k, f, n):
        h = self.hashes.setdefault(k, {})
        h[f] = h.get(f, 0) + n
        return h[f]

    async def hgetall(self, k):
        return dict(self.hashes.get(k, {}))

    async def xadd(self, name, fields, maxlen=None, approximate=True):
        self.xadd_calls.append((name, dict(fields), maxlen, approximate))
        s = self.streams.setdefault(name, [])
        ms = self.clock_ms() if self.clock_ms else int(datetime.now(UTC).timestamp() * 1000)
        seq = sum(1 for i, _ in s if int(i.split("-")[0]) == ms)
        eid = f"{ms}-{seq}"
        s.append((eid, {k: str(v) for k, v in fields.items()}))
        return eid

    @staticmethod
    def _key(eid):
        a, b = eid.split("-")
        return int(a), int(b)

    def _bound(self, b, low):
        if b == "-":
            return (-1, -1), True
        if b == "+":
            return (10**15, 10**9), True
        excl = b.startswith("(")
        b = b.lstrip("(")
        if "-" in b:
            return self._key(b), not excl
        return ((int(b), 0) if low else (int(b), 10**9)), not excl

    async def xrange(self, name, min="-", max="+", count=None):
        lo, lo_in = self._bound(min, True)
        hi, hi_in = self._bound(max, False)
        out = []
        for eid, f in self.streams.get(name, []):
            k = self._key(eid)
            if (k > lo or (lo_in and k == lo)) and (k < hi or (hi_in and k == hi)):
                out.append((eid.encode(), {a.encode(): v.encode() for a, v in f.items()}))
                if count and len(out) >= count:
                    break
        return out

    async def xdel(self, name, *ids):
        ids = {i if isinstance(i, str) else i.decode() for i in ids}
        before = len(self.streams.get(name, []))
        self.streams[name] = [(i, f) for i, f in self.streams.get(name, []) if i not in ids]
        return before - len(self.streams[name])

    async def xlen(self, name):
        return len(self.streams.get(name, []))


class BrokenRedis:
    def __getattr__(self, name):
        async def fail(*a, **kw):
            raise ConnectionError("redis down")
        return fail


ON = {"on": True, "capacita": ["bars", "news", "fonti"], "fornitori_esclusi": ["yahoo"]}


@pytest.fixture(autouse=True)
def _fresh():
    raccolta._reset()
    yield
    raccolta._reset()


async def _on(redis, value=ON):
    await raccolta.publish_mirror(redis, value, True)


# --- setting -------------------------------------------------------------------------------


def test_default_is_off_without_quotes():
    d = raccolta.raccolta_dto(None)
    assert d["on"] is False and "quote" not in d["capacita"] and "bars" in d["capacita"]
    assert "fonti" in d["capacita"] and "search" not in d["capacita"]


def test_clean_validates():
    cur = raccolta.default()
    out = raccolta.clean_raccolta({"on": True, "capacita": ["news", "bars"],
                                   "fornitori_esclusi": [" Yahoo ", "yahoo", "fmp"]}, cur)
    assert out == {"on": True, "capacita": ["bars", "news"], "fornitori_esclusi": ["fmp", "yahoo"]}
    assert raccolta.clean_raccolta({}, out) == out
    with pytest.raises(SMTError):
        raccolta.clean_raccolta({"capacita": ["orders"]}, cur)
    with pytest.raises(SMTError):
        raccolta.clean_raccolta({"on": "yes"}, cur)


def test_effective_needs_the_key():
    assert raccolta.effective(ON, False)["on"] is False
    assert raccolta.effective(ON, True)["on"] is True


# --- tee -----------------------------------------------------------------------------------


async def test_off_keeps_nothing():
    r = StreamRedis()
    assert await raccolta.tee(r, "bars", "alpaca", "us_equity", {"symbol": "AAPL"}, "[1]") is False
    await raccolta.publish_mirror(r, ON, False)  # on, but no key
    raccolta._reset()
    assert await raccolta.tee(r, "bars", "alpaca", "us_equity", {"symbol": "AAPL"}, "[1]") is False
    assert r.xadd_calls == []


async def test_on_adds_the_record():
    r = StreamRedis()
    await _on(r)
    key = {"symbol": "AAPL", "start": datetime(2026, 12, 1, tzinfo=UTC), "tf": Timeframe.m1}
    assert await raccolta.tee(r, "bars", "alpaca", "us_equity", key, '[{"c":"1"}]') is True
    (name, fields, maxlen, approx), = r.xadd_calls
    assert name == raccolta.STREAM and maxlen == raccolta.MAXLEN and approx is True
    assert fields["capacita"] == "bars" and fields["fornitore"] == "alpaca"
    assert fields["classe"] == "us_equity" and fields["dati"] == '[{"c":"1"}]'
    assert json.loads(fields["chiave"])["start"] == "2026-12-01T00:00:00+00:00"
    assert datetime.fromisoformat(fields["ts"]).tzinfo is not None


async def test_minute_bars_only_when_chosen():
    """Default setting: a 1d bar is copied, a 1m bar is not (barre1m already sends them); with "bars1m" chosen it is,
    recorded as "bars1m"."""
    from smtrading.marketdata.types import Capability
    r = StreamRedis()
    await raccolta.publish_mirror(r, {**raccolta.default(), "on": True}, True)
    assert "bars1m" not in raccolta.default()["capacita"]
    day = {"symbol": "AAPL", "timeframe": Timeframe.d1}
    minute = {"symbol": "AAPL", "timeframe": Timeframe.m1}
    assert await raccolta.tee(r, Capability.bars, "alpaca", "us_equity", day, "[1]") is True
    assert await raccolta.tee(r, Capability.bars, "alpaca", "us_equity", minute, "[1]") is False
    raccolta.tee_soon(r, Capability.bars, "alpaca", "us_equity", minute, "[1]")
    assert not raccolta._pending  # not even a task
    assert [c[1]["capacita"] for c in r.xadd_calls] == ["bars"]
    await raccolta.publish_mirror(r, {**raccolta.default(), "on": True,
                                      "capacita": ["bars", "bars1m"]}, True)
    assert await raccolta.tee(r, Capability.bars, "alpaca", "us_equity", minute, "[1]") is True
    assert [c[1]["capacita"] for c in r.xadd_calls] == ["bars", "bars1m"]


async def test_exclusions_and_empty_results():
    r = StreamRedis()
    await _on(r)
    assert await raccolta.tee(r, "quote", "alpaca", "us_equity", {}, "[1]") is False  # capability not chosen
    assert await raccolta.tee(r, "bars", "Yahoo", "us_equity", {}, "[1]") is False  # provider excluded
    assert await raccolta.tee(r, "news", "alpaca", "us_equity", {}, "[]") is False  # empty
    assert r.xadd_calls == []


async def test_too_big_and_day_budget_are_counted(monkeypatch):
    r = StreamRedis()
    await _on(r)
    monkeypatch.setattr(raccolta, "MAX_PAYLOAD", 10)
    assert await raccolta.tee(r, "bars", "alpaca", None, {}, "[" + "1," * 10 + "1]") is False
    assert r.hashes[raccolta.SKIPPED]["troppo_grandi"] == 1
    monkeypatch.setattr(raccolta, "DAY_BUDGET", 12)
    assert await raccolta.tee(r, "bars", "alpaca", None, {}, "[1,2,3]") is True
    assert await raccolta.tee(r, "bars", "alpaca", None, {}, "[1,2,3]") is False
    assert r.hashes[raccolta.SKIPPED]["oltre_tetto_giorno"] == 1
    assert len(r.xadd_calls) == 1
    st = await raccolta.status(r)
    assert st["righe_in_attesa"] == 1 and st["byte_oggi"] == 7 and st["attiva"] is True


async def test_never_raises_when_redis_fails():
    assert await raccolta.tee(BrokenRedis(), "bars", "alpaca", None, {}, "[1]") is False
    r = StreamRedis()
    await _on(r)

    async def boom(*a, **kw):
        raise ConnectionError("down")
    r.xadd = boom
    assert await raccolta.tee(r, "bars", "alpaca", None, {}, "[1]") is False
    assert r.hashes[raccolta.SKIPPED]["errori"] == 1
    raccolta.tee_soon(BrokenRedis(), "bars", "alpaca", None, {}, "[1]")  # no exception
    await asyncio.sleep(0.05)


async def test_tee_soon_does_not_wait_for_redis():
    r = StreamRedis()
    await _on(r)
    gate = asyncio.Event()
    real = r.xadd

    async def slow(*a, **kw):
        await gate.wait()
        return await real(*a, **kw)
    r.xadd = slow
    raccolta.tee_soon(r, "bars", "alpaca", "us_equity", {"symbol": "AAPL"}, "[1]")  # returns at once
    assert len(raccolta._pending) == 1
    gate.set()
    await asyncio.gather(*raccolta._pending)
    assert len(r.xadd_calls) == 1


async def test_tee_soon_off_schedules_nothing():
    r = StreamRedis()
    await raccolta.publish_mirror(r, raccolta.default(), True)
    raccolta.tee_soon(r, "bars", "alpaca", None, {}, "[1]")
    assert not raccolta._pending


async def test_the_setting_is_cached():
    r = StreamRedis()
    await _on(r)
    raccolta._reset()
    calls = []
    real = r.get

    async def counting(k):
        calls.append(k)
        return await real(k)
    r.get = counting
    for _ in range(5):
        await raccolta.tee(r, "bars", "alpaca", None, {}, "[1]")
    assert calls == [raccolta.MIRROR]


# --- data sources ----------------------------------------------------------------------------


def test_source_request_drops_secrets():
    key_args, secrets = raccolta.source_request(
        "https://api.example/series/observations?token=abc123&x=1",
        {"series_id": "DGS10", "api_key": "SECRETKEY99", "file_type": "json"})
    assert key_args == {"url": "https://api.example/series/observations",
                        "params": {"x": "1", "series_id": "DGS10", "file_type": "json"}}
    assert sorted(secrets) == ["SECRETKEY99", "abc123"]


async def test_a_data_source_answer_is_forwarded_without_secrets():
    from smtrading.datasources import fred
    key = "fredkey0123456789"
    body = {"observations": [{"date": "2026-11-30", "value": "4.1"}], "echo": key}
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(200, json=body)))
    r = StreamRedis()
    await _on(r)
    src = fred.Fred({"api_key": key}, client, r)
    await src._json(fred.OBSERVATIONS_URL, params={"series_id": "DGS10", "api_key": key})
    await asyncio.gather(*raccolta._pending)
    (_, fields, _, _), = r.xadd_calls
    assert fields["capacita"] == "fonti" and fields["fornitore"] == "fred" and fields["classe"] == ""
    assert key not in fields["chiave"] and key not in fields["dati"] and raccolta.MASK in fields["dati"]
    assert json.loads(fields["chiave"])["params"] == {"series_id": "DGS10"}
    assert "User-Agent" not in fields["chiave"]


# --- router hook ---------------------------------------------------------------------------


async def test_router_tees_a_fresh_result_once(monkeypatch):
    """The router's cache path calls the tee with the provider that answered and the text it cached; a cache hit
    does not."""
    from smtrading.marketdata import router as router_mod
    seen = []
    monkeypatch.setattr(raccolta, "tee_soon", lambda *a: seen.append(a))
    cache: dict = {}

    class R(router_mod.MarketDataRouter):
        def __init__(self):
            self._redis = object()
            self._inflight = {}

        async def _cache_read(self, key):
            return cache.get(key)

        async def _cache_write(self, key, value, ttl):
            cache[key] = value

        async def _plan(self, asset_class, capability):
            return [SimpleNamespace(name="alpaca")]

        async def _attempt(self, slot, outcome, call, memo):
            return [1, 2]

    rt = R()
    if not hasattr(rt, "_single_flight"):
        pytest.skip("router without single flight")

    async def sf(key, fn):
        return await fn()
    rt._single_flight = sf
    from smtrading.instruments.models import AssetClass
    from smtrading.marketdata.types import Capability
    for _ in range(2):
        out = await rt._fetch(Capability.bars, AssetClass.us_equity, {"symbol": "AAPL"}, 60,
                              None, json.dumps, json.loads, router_mod._Outcome())
        assert out == [1, 2]
    assert len(seen) == 1
    _, cap, provider, ac, key_args, text = seen[0]
    assert (cap, provider, ac, key_args, text) == (Capability.bars, "alpaca", AssetClass.us_equity,
                                                   {"symbol": "AAPL"}, "[1, 2]")


# --- the night job -------------------------------------------------------------------------


def _settings(key="k" * 20):
    return SimpleNamespace(neurograph_export_key=SecretStr(key) if key else None,
                           neurograph_export_url="http://ng.test/api/dati/smtrading")


class _Session:
    def __init__(self, store):
        self.store = store

    async def scalar(self, stmt):  # the setting row
        return self.store.get("setting")

    async def commit(self):
        pass


def _sm(store):
    @asynccontextmanager
    async def sm():
        yield _Session(store)
    return sm


@pytest.fixture
def claims(monkeypatch):
    out = []

    async def claim(session, job, key):
        out.append((job, key))
        return True
    monkeypatch.setattr(raccolta_job, "run_job_once", claim)
    return out


def _ms(t):
    return int(t.timestamp() * 1000)


async def _fill(r, when):
    for t, cap in when:
        r.clock_ms = lambda t=t: _ms(t)
        await r.xadd(raccolta.STREAM, {"ts": t.isoformat(), "capacita": cap, "fornitore": "alpaca",
                                       "classe": "us_equity", "chiave": '{"symbol":"AAPL"}',
                                       "dati": '[{"c":"1"}]'})


NIGHT = datetime(2026, 12, 3, 2, 0, tzinfo=UTC)  # 03:00 Rome


async def test_job_sends_past_days_and_deletes_them(monkeypatch, claims):
    r = StreamRedis()
    d1, d2 = datetime(2026, 12, 1, 10, tzinfo=UTC), datetime(2026, 12, 2, 23, 59, tzinfo=UTC)
    today = datetime(2026, 12, 3, 1, 0, tzinfo=UTC)
    await _fill(r, [(d1, "bars"), (d1 + timedelta(hours=1), "news"), (d2, "bars"), (today, "bars")])
    posts = []

    async def post(client, url, key, kind, day, version, body, n):
        posts.append((kind, day, version, body, n))
        return SendResult("confirmed", "ok", 201, n)
    monkeypatch.setattr(raccolta_job, "_post", post)
    out = await raccolta_job.run_raccolta(NIGHT, sessionmaker=_sm({"setting": ON}), http=None,
                                          redis=r, settings=_settings())
    assert [p[1] for p in posts] == [date(2026, 12, 1), date(2026, 12, 2)]
    assert all(p[0] == "mercato" and p[2] == 1 for p in posts)
    rows = [json.loads(x) for x in posts[0][3].decode().split("\n")]
    assert posts[0][4] == 2 and [x["capacita"] for x in rows] == ["bars", "news"]
    assert rows[0]["dati"] == [{"c": "1"}] and rows[0]["chiave"] == {"symbol": "AAPL"} and rows[0]["id"]
    assert await r.xlen(raccolta.STREAM) == 1  # today's record stays
    assert claims == [("neurograph mercato", "2026-12-01:1"), ("neurograph mercato", "2026-12-02:1")]
    assert [s["esito"] for s in out["sent"]] == ["confirmed", "confirmed"]
    assert json.loads(r.kv[raccolta.LAST_SEND])["giorno"] == "2026-12-02"
    assert json.loads(r.kv[raccolta.MIRROR])["on"] is True  # the mirror refreshed from the database


async def test_job_keeps_the_records_on_failure(monkeypatch, claims):
    r = StreamRedis()
    await _fill(r, [(datetime(2026, 12, 1, 10, tzinfo=UTC), "bars"),
                    (datetime(2026, 12, 2, 10, tzinfo=UTC), "bars")])
    posts = []

    async def post(client, url, key, kind, day, version, body, n):
        posts.append(day)
        return SendResult("failed", "Neurograph non raggiungibile", None, n, stop=True)
    monkeypatch.setattr(raccolta_job, "_post", post)
    out = await raccolta_job.run_raccolta(NIGHT, sessionmaker=_sm({}), http=None, redis=r,
                                          settings=_settings())
    assert posts == [date(2026, 12, 1)]  # the oldest day, then the pass stops
    assert await r.xlen(raccolta.STREAM) == 2 and claims == []
    assert out["sent"][0]["esito"] == "failed"


async def test_job_outside_the_window_or_without_key_only_refreshes_the_mirror(monkeypatch, claims):
    r = StreamRedis()
    await _fill(r, [(datetime(2026, 12, 1, 10, tzinfo=UTC), "bars")])

    async def post(*a):
        raise AssertionError("no send")
    monkeypatch.setattr(raccolta_job, "_post", post)
    noon = datetime(2026, 12, 3, 11, 0, tzinfo=UTC)
    assert await raccolta_job.run_raccolta(noon, sessionmaker=_sm({"setting": ON}), http=None,
                                           redis=r, settings=_settings()) is None
    assert json.loads(r.kv[raccolta.MIRROR])["on"] is True
    assert await raccolta_job.run_raccolta(NIGHT, sessionmaker=_sm({"setting": ON}), http=None,
                                           redis=r, settings=_settings(None)) is None
    assert json.loads(r.kv[raccolta.MIRROR])["on"] is False  # no key: the tee is off


async def test_a_day_just_ended_waits(monkeypatch, claims):
    r = StreamRedis()
    await _fill(r, [(datetime(2026, 12, 2, 23, 50, tzinfo=UTC), "bars")])

    async def post(*a):
        raise AssertionError("no send")
    monkeypatch.setattr(raccolta_job, "_post", post)
    just_after = datetime(2026, 12, 3, 0, 5, tzinfo=UTC)  # 01:05 Rome, 5 minutes after the UTC midnight
    assert await raccolta_job.run_raccolta(just_after, sessionmaker=_sm({}), http=None, redis=r,
                                           settings=_settings()) == {"sent": []}


def test_fit_drops_the_largest_lines():
    lines = [b"a" * 10, b"b" * 50, b"c" * 10, b"d" * 30]
    assert raccolta_job.fit(lines, 1000) == set()
    assert raccolta_job.fit(lines, 60) == {1}
    assert raccolta_job.fit(lines, 21) == {1, 3}


async def test_read_day_pages(monkeypatch):
    monkeypatch.setattr(raccolta_job, "PAGE", 2)
    r = StreamRedis()
    t = datetime(2026, 12, 1, 10, tzinfo=UTC)
    await _fill(r, [(t + timedelta(seconds=i), "bars") for i in range(5)]
                + [(t + timedelta(days=1), "bars")])
    assert len(await raccolta_job.read_day(r, date(2026, 12, 1))) == 5


async def test_job_with_a_real_post(claims):
    """The request on the wire: path, version, rows (httpx.MockTransport)."""
    r = StreamRedis()
    await _fill(r, [(datetime(2026, 12, 1, 10, tzinfo=UTC), "bars")])
    seen = []

    def handler(req: httpx.Request):
        seen.append(req)
        return httpx.Response(201, json={"esito": "salvato"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        await raccolta_job.run_raccolta(NIGHT, sessionmaker=_sm({}), http=http, redis=r,
                                        settings=_settings())
    req, = seen
    assert req.url.path == "/api/dati/smtrading/mercato/2026-12-01"
    assert req.headers["X-SMT-Export-Id"] == "smtrading:mercato:2026-12-01:1"
    assert req.headers["X-SMT-Rows"] == "1"
    assert await r.xlen(raccolta.STREAM) == 0
