"""«Raccolta» for Sestante (smtrading.neurograph.raccolta and raccolta_job) against an in-memory Redis with streams
and a fake Sestante: the tee (off, on, exclusions, bounds, never raises, never blocks), the data sources' secrets,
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

    async def delete(self, *ks):
        return sum(self.kv.pop(k, None) is not None for k in ks)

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

    async def xrevrange(self, name, max="+", min="-", count=None):
        out = list(reversed(await self.xrange(name, min, max)))
        return out[:count] if count else out

    async def xdel(self, name, *ids):
        ids = {i if isinstance(i, str) else i.decode() for i in ids}
        before = len(self.streams.get(name, []))
        self.streams[name] = [(i, f) for i, f in self.streams.get(name, []) if i not in ids]
        return before - len(self.streams[name])

    async def xlen(self, name):
        return len(self.streams.get(name, []))

    async def memory_usage(self, name, samples=None):
        """Like MEMORY USAGE: about the bytes of the stream's fields (None when the key does not exist)."""
        if not self.streams.get(name):
            return None
        return sum(len(k) + len(v) for _, f in self.streams[name] for k, v in f.items())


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
    (name, fields, maxlen, _approx), = r.xadd_calls
    assert name == raccolta.STREAM and maxlen is None  # no trimming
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


async def test_no_size_cap():
    """Big payloads and many of them are all kept: no size limit, no daily budget, no trimming."""
    r = StreamRedis()
    await _on(r)
    big = "[" + ",".join(["1"] * 1_500_000) + "]"  # about 3 MB
    for _ in range(25):  # 75 MB in one day
        assert await raccolta.tee(r, "bars", "alpaca", None, {}, big) is True
    assert len(r.xadd_calls) == 25 and raccolta.SKIPPED not in r.hashes
    st = await raccolta.status(r)
    assert st["righe_in_attesa"] == 25 and st["attiva"] is True and st["scartati"] == {}


async def test_pending_bound_is_counted(monkeypatch):
    """The one remaining reason not to keep a record: too many tasks waiting at once."""
    monkeypatch.setattr(raccolta, "MAX_PENDING", 2)
    r = StreamRedis()
    await _on(r)
    gate = asyncio.Event()
    real = r.xadd

    async def slow(*a, **kw):
        await gate.wait()
        return await real(*a, **kw)
    r.xadd = slow
    for _ in range(4):
        raccolta.tee_soon(r, "bars", "alpaca", None, {}, "[1]")
    await asyncio.sleep(0.01)
    gate.set()
    while raccolta._pending:
        await asyncio.gather(*list(raccolta._pending))
    assert len(r.xadd_calls) == 2 and r.hashes[raccolta.SKIPPED]["coda_piena"] == 2
    assert (await raccolta.status(r))["scartati"] == {"coda_piena": 2}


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

        async def _attempt(self, slot, outcome, call, memo, **kwargs):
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


# --- the job ---------------------------------------------------------------------------------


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


def _ms(t):
    return int(t.timestamp() * 1000)


async def _fill(r, when, dati='[{"c":"1"}]'):
    for t, cap in when:
        r.clock_ms = lambda t=t: _ms(t)
        await r.xadd(raccolta.STREAM, {"ts": t.isoformat(), "capacita": cap, "fornitore": "alpaca",
                                       "classe": "us_equity", "chiave": '{"symbol":"AAPL"}',
                                       "dati": dati})


NOON = datetime(2026, 12, 3, 11, 0, tzinfo=UTC)  # any hour
SM_ON = {"setting": ON}


def _poster(monkeypatch, answer=lambda day, part, n: SendResult("confirmed", "ok", 201, n)):
    posts = []

    async def post(client, url, key, kind, day, part, body, n, extra_headers=None):
        posts.append({"kind": kind, "day": day, "part": part, "body": body, "n": n, "headers": extra_headers,
                      "rows": [json.loads(x) for x in body.decode().split("\n")]})
        return answer(day, part, n)
    monkeypatch.setattr(raccolta_job, "_post", post)
    return posts


def test_part_name_from_the_first_id():
    assert raccolta_job.part_of("1764633600123-0") == "1764633600123000"
    assert raccolta_job.part_of("1764633600123-42") == "1764633600123042"
    assert raccolta_job.part_of("1764633600123-1500") == "1764633600123999"


async def test_sends_every_day_and_deletes_after_confirmation(monkeypatch):
    r = StreamRedis()
    d1, d2 = datetime(2026, 12, 1, 10, tzinfo=UTC), datetime(2026, 12, 3, 10, 59, tzinfo=UTC)
    await _fill(r, [(d1, "bars"), (d1 + timedelta(hours=1), "news"), (d2, "bars")])
    first = (await r.xrange(raccolta.STREAM, "-", "+", count=1))[0][0].decode()
    posts = _poster(monkeypatch)
    out = await raccolta_job.run_raccolta(NOON, sessionmaker=_sm(SM_ON), http=None, redis=r,
                                          settings=_settings())
    assert [(p["day"], p["n"]) for p in posts] == [(date(2026, 12, 1), 2), (date(2026, 12, 3), 1)]
    assert posts[0]["kind"] == "mercato" and posts[0]["part"] == raccolta_job.part_of(first)
    rows = posts[0]["rows"]
    assert [x["capacita"] for x in rows] == ["bars", "news"] and rows[0]["id"] == first
    assert rows[0]["dati"] == [{"c": "1"}] and rows[0]["chiave"] == {"symbol": "AAPL"}
    assert await r.xlen(raccolta.STREAM) == 0  # today's records too: sending is continuous
    assert [s["esito"] for s in out["sent"]] == ["confirmed", "confirmed"]
    st = await raccolta.status(r, NOON)
    assert st["parti_oggi"] == 2 and st["byte_inviati_oggi"] == sum(len(p["body"]) for p in posts)
    assert st["ultimo_invio"]["giorno"] == "2026-12-03" and st["righe_in_attesa"] == 0
    assert json.loads(r.kv[raccolta.MIRROR])["on"] is True  # the mirror refreshed from the database


async def test_a_big_day_goes_in_several_parts(monkeypatch):
    monkeypatch.setattr(raccolta_job, "PART_BYTES", 1000)
    monkeypatch.setattr(raccolta_job, "PAGE", 3)  # parts across pages
    r = StreamRedis()
    t = datetime(2026, 12, 1, 10, tzinfo=UTC)
    await _fill(r, [(t + timedelta(seconds=i), "bars") for i in range(10)], dati='"' + "x" * 300 + '"')
    ids = [i.decode() for i, _ in await r.xrange(raccolta.STREAM)]
    posts = _poster(monkeypatch)
    await raccolta_job.run_raccolta(NOON, sessionmaker=_sm(SM_ON), http=None, redis=r,
                                    settings=_settings())
    assert len(posts) > 1 and all(len(p["body"]) <= 1000 for p in posts)
    assert [x["id"] for p in posts for x in p["rows"]] == ids  # every record once, in order
    assert [p["part"] for p in posts] == [raccolta_job.part_of(p["rows"][0]["id"]) for p in posts]
    assert len({p["part"] for p in posts}) == len(posts)
    assert await r.xlen(raccolta.STREAM) == 0


async def test_a_record_bigger_than_a_part_goes_alone(monkeypatch):
    monkeypatch.setattr(raccolta_job, "PART_BYTES", 100)
    r = StreamRedis()
    await _fill(r, [(datetime(2026, 12, 1, 10, tzinfo=UTC), "bars")], dati='"' + "x" * 500 + '"')
    posts = _poster(monkeypatch)
    await raccolta_job.run_raccolta(NOON, sessionmaker=_sm(SM_ON), http=None, redis=r,
                                    settings=_settings())
    assert [p["n"] for p in posts] == [1] and await r.xlen(raccolta.STREAM) == 0


async def test_only_confirmed_parts_are_deleted(monkeypatch):
    """A refused part keeps its records and holds the rest of its day; the other days go on; the next pass
    sends the same part again, grown by the records that came after."""
    monkeypatch.setattr(raccolta_job, "PART_BYTES", 400)
    r = StreamRedis()
    d1, d2 = datetime(2026, 12, 1, 10, tzinfo=UTC), datetime(2026, 12, 2, 10, tzinfo=UTC)
    await _fill(r, [(d1 + timedelta(seconds=i), "bars") for i in range(6)]
                + [(d2, "bars")], dati='"' + "x" * 100 + '"')
    calls = []

    def answer(day, part, n):
        calls.append(day)
        if day == date(2026, 12, 1) and len(calls) == 2:
            return SendResult("failed", "errore 500", 500, n)
        return SendResult("confirmed", "ok", 201, n)
    posts = _poster(monkeypatch, answer)
    await raccolta_job.run_raccolta(NOON, sessionmaker=_sm(SM_ON), http=None, redis=r,
                                    settings=_settings())
    # day 1: the first part confirmed, the second refused, the rest of day 1 not sent; day 2 sent
    assert [p["day"] for p in posts] == [date(2026, 12, 1), date(2026, 12, 1), date(2026, 12, 2)]
    sent_first = {x["id"] for x in posts[0]["rows"]}
    left = {i.decode() for i, _ in await r.xrange(raccolta.STREAM)}
    assert left and not left & sent_first and all(raccolta_job.day_of(i) == date(2026, 12, 1)
                                                  for i in left)
    failed = posts[1]
    assert failed["part"] == raccolta_job.part_of(min(left, key=StreamRedis._key))
    # next pass: the same part name again, now confirmed
    posts.clear()
    await raccolta_job.run_raccolta(NOON, sessionmaker=_sm(SM_ON), http=None, redis=r,
                                    settings=_settings())
    assert posts[0]["part"] == failed["part"] and posts[0]["n"] >= failed["n"]
    assert await r.xlen(raccolta.STREAM) == 0


async def test_unreachable_ends_the_pass(monkeypatch):
    r = StreamRedis()
    await _fill(r, [(datetime(2026, 12, 1, 10, tzinfo=UTC), "bars"),
                    (datetime(2026, 12, 2, 10, tzinfo=UTC), "bars")])
    posts = _poster(monkeypatch, lambda d, p, n: SendResult("failed", "Il Sestante non raggiungibile",
                                                            None, n, stop=True))
    out = await raccolta_job.run_raccolta(NOON, sessionmaker=_sm(SM_ON), http=None, redis=r,
                                          settings=_settings())
    assert [p["day"] for p in posts] == [date(2026, 12, 1)]
    assert await r.xlen(raccolta.STREAM) == 2 and out["sent"][0]["esito"] == "failed"
    assert (await raccolta.status(r, NOON))["parti_oggi"] == 0


async def test_without_key_or_off_only_refreshes_the_mirror(monkeypatch):
    r = StreamRedis()
    await _fill(r, [(datetime(2026, 12, 1, 10, tzinfo=UTC), "bars")])

    async def post(*a):
        raise AssertionError("no send")
    monkeypatch.setattr(raccolta_job, "_post", post)
    assert await raccolta_job.run_raccolta(NOON, sessionmaker=_sm({}), http=None, redis=r,
                                           settings=_settings()) is None  # setting off
    assert json.loads(r.kv[raccolta.MIRROR])["on"] is False
    assert await raccolta_job.run_raccolta(NOON, sessionmaker=_sm(SM_ON), http=None, redis=r,
                                           settings=_settings(None)) is None  # no key
    assert json.loads(r.kv[raccolta.MIRROR])["on"] is False
    assert await r.xlen(raccolta.STREAM) == 1


async def test_with_a_real_post():
    """The request on the wire: path, export id with the part, rows (httpx.MockTransport)."""
    r = StreamRedis()
    await _fill(r, [(datetime(2026, 12, 1, 10, tzinfo=UTC), "bars")])
    eid = (await r.xrange(raccolta.STREAM))[0][0].decode()
    seen = []

    def handler(req: httpx.Request):
        seen.append(req)
        return httpx.Response(201, json={"esito": "salvato"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        await raccolta_job.run_raccolta(NOON, sessionmaker=_sm(SM_ON), http=http, redis=r,
                                        settings=_settings())
    req, = seen
    assert req.url.path == "/api/dati/smtrading/mercato/2026-12-01"
    assert req.headers["X-SMT-Export-Id"] == f"smtrading:mercato:2026-12-01:{raccolta_job.part_of(eid)}"
    assert req.headers["X-SMT-Rows"] == "1" and req.headers["Authorization"] == "Bearer " + "k" * 20
    assert await r.xlen(raccolta.STREAM) == 0


# --- S2 (Matteo 15/12, Sestante posta 53-56): over 4 GB the new parts go to disk, nothing is lost ---------------------

from smtrading.neurograph import raccolta_disco


@pytest.fixture
def coda(tmp_path, monkeypatch):
    d = tmp_path / "raccolta-coda"
    d.mkdir()
    monkeypatch.setenv("SMT_RACCOLTA_CODA_DIR", str(d))
    alerts, levels = [], []

    async def alert(sessionmaker, text, level="warning"):
        alerts.append(text)
        levels.append(level)
    monkeypatch.setattr(raccolta_disco, "_alert", alert)
    monkeypatch.setattr(raccolta_disco, "_free_bytes", lambda path: 500 * 1024**3)
    return SimpleNamespace(dir=d, alerts=alerts, levels=levels)


def _ids(r):
    return [e for e, _ in r.streams.get(raccolta.STREAM, [])]


def _disk_ids(d):
    out = []
    for f in sorted(d.glob("*.jsonl")):
        out += [json.loads(x)["id"] for x in f.read_text().split("\n")]
    return out


async def _thirty(r):
    t = datetime(2026, 12, 1, 23, 59, 50, tzinfo=UTC)  # across midnight: two UTC days
    await _fill(r, [(t + timedelta(seconds=i), "bars") for i in range(30)], dati='"' + "x" * 200 + '"')
    return _ids(r)


async def test_over_the_cap_the_newest_records_go_to_disk_in_order(coda, monkeypatch):
    monkeypatch.setattr(raccolta_disco, "REDIS_CAP_BYTES", 3000)
    monkeypatch.setattr(raccolta_job, "PART_BYTES", 2000)
    r = StreamRedis()
    ids = await _thirty(r)
    stato = await raccolta_disco.gestisci_coda(r, NOON, sessionmaker=None)
    left, disk = _ids(r), _disk_ids(coda.dir)
    assert left + disk == ids  # nothing lost, nothing twice: the oldest stay in Redis, the newest on disk
    assert await r.memory_usage(raccolta.STREAM) <= 3000 and disk
    files = sorted(coda.dir.glob("*.jsonl"))
    assert len(files) > 1 and all(f.stat().st_size <= 2000 for f in files)
    for f in files:  # one part per file: its name is the part name of its first record, plus its UTC day
        rows = [json.loads(x) for x in f.read_text().split("\n")]
        assert f.name == f"{raccolta_job.part_of(rows[0]['id'])}-{raccolta_job.day_of(rows[0]['id'])}.jsonl"
        assert {raccolta_job.day_of(x["id"]) for x in rows} == {raccolta_job.day_of(rows[0]["id"])}
        assert rows[0]["dati"] == "x" * 200 and rows[0]["chiave"] == {"symbol": "AAPL"}
    assert not list(coda.dir.glob("*.partial"))
    assert stato["disco_pezzi"] == len(files) and stato["disco_giorni"] == sorted(
        {raccolta_job.day_of(i).isoformat() for i in disk})
    assert stato["coda_redis_byte"] == await r.memory_usage(raccolta.STREAM)
    assert stato["disco_byte"] == sum(f.stat().st_size for f in files)
    # under the cap: nothing moves
    before = (_ids(r), _disk_ids(coda.dir))
    await raccolta_disco.gestisci_coda(r, NOON, sessionmaker=None)
    assert (_ids(r), _disk_ids(coda.dir)) == before


async def test_redis_first_then_the_disk_in_the_same_format(coda, monkeypatch):
    monkeypatch.setattr(raccolta_disco, "REDIS_CAP_BYTES", 3000)
    monkeypatch.setattr(raccolta_job, "PART_BYTES", 2000)
    r = StreamRedis()
    await _thirty(r)
    await raccolta_disco.gestisci_coda(r, NOON, sessionmaker=None)
    in_redis, on_disk = _ids(r), _disk_ids(coda.dir)
    posts = _poster(monkeypatch)
    await raccolta_job.run_raccolta(NOON, sessionmaker=_sm(SM_ON), http=None, redis=r, settings=_settings())
    assert [x["id"] for p in posts for x in p["rows"]] == in_redis + on_disk  # Redis first, then the disk in order
    assert all(p["kind"] == "mercato" and p["part"] == raccolta_job.part_of(p["rows"][0]["id"]) for p in posts)
    assert all(p["day"] == raccolta_job.day_of(p["rows"][0]["id"]) for p in posts)
    assert await r.xlen(raccolta.STREAM) == 0 and not list(coda.dir.iterdir())
    h = posts[-1]["headers"]
    assert set(h) == {"X-SMT-Coda-Redis-Byte", "X-SMT-Coda-Disco-Pezzi", "X-SMT-Coda-Disco-Giorni",
                      "X-SMT-Coda-Avviso"}
    assert h["X-SMT-Coda-Avviso"] == "0" and int(h["X-SMT-Coda-Disco-Pezzi"]) >= 1
    assert (await raccolta.status(r, NOON))["parti_oggi"] == len(posts)


async def test_a_disk_part_not_confirmed_stays_on_disk(coda, monkeypatch):
    monkeypatch.setattr(raccolta_disco, "REDIS_CAP_BYTES", 3000)
    monkeypatch.setattr(raccolta_job, "PART_BYTES", 2000)
    r = StreamRedis()
    await _thirty(r)
    await raccolta_disco.gestisci_coda(r, NOON, sessionmaker=None)
    names = {f.name.split("-")[0] for f in coda.dir.glob("*.jsonl")}
    refused = min(names)

    def answer(day, part, n):
        return SendResult("failed", "errore 500", 500, n) if part == refused else SendResult("confirmed", "ok", 201, n)
    posts = _poster(monkeypatch, answer)
    await raccolta_job.run_raccolta(NOON, sessionmaker=_sm(SM_ON), http=None, redis=r, settings=_settings())
    assert [f.name.split("-")[0] for f in coda.dir.glob("*.jsonl")] == [refused]  # the others went
    assert any(p["part"] == refused for p in posts) and len(names) > 1
    # unreachable: the pass ends at the first disk part, every file stays
    await _fill(r, [(datetime(2026, 12, 3, 10, tzinfo=UTC), "bars")])
    posts.clear()
    monkeypatch.setattr(raccolta_job, "_post", _unreachable)
    await raccolta_job.run_raccolta(NOON, sessionmaker=_sm(SM_ON), http=None, redis=r, settings=_settings())
    assert [f.name.split("-")[0] for f in coda.dir.glob("*.jsonl")] == [refused] and await r.xlen(raccolta.STREAM) == 1


async def _unreachable(client, url, key, kind, day, part, body, n, extra_headers=None):
    return SendResult("failed", "Il Sestante non raggiungibile", None, n, stop=True)


async def test_queue_over_2_gb_is_an_avviso_alerted_once(coda, monkeypatch):
    monkeypatch.setattr(raccolta_disco, "AVVISO_BYTES", 1000)
    r = StreamRedis()
    await _thirty(r)
    stato = await raccolta_disco.gestisci_coda(r, NOON, sessionmaker=None)
    assert stato["avviso"] is True and any("oltre" in m for m in stato["avviso_motivi"])
    assert len(coda.alerts) == 1 and "Sestante" in coda.alerts[0]
    await raccolta_disco.gestisci_coda(r, NOON, sessionmaker=None)
    assert len(coda.alerts) == 1  # same situation: no new message
    st = await raccolta.status(r, NOON)  # the portal's status carries the queue
    assert st["coda"]["avviso"] is True and st["coda"]["coda_redis_byte"] == stato["coda_redis_byte"]
    job = raccolta_job.NeurographRaccoltaJob(_sm({}), None, r, clock=lambda: NOON, settings=_settings())
    await job.tick()
    assert job.info()["avviso"].startswith("coda per il Sestante") and job.info()["coda_redis_byte"] > 0
    # back under: the avviso clears, a later crossing alerts again
    r.streams[raccolta.STREAM] = []
    stato = await raccolta_disco.gestisci_coda(r, NOON, sessionmaker=None)
    assert stato["avviso"] is False and stato["coda_redis_byte"] == 0
    await _thirty(r)
    await raccolta_disco.gestisci_coda(r, NOON, sessionmaker=None)
    assert len(coda.alerts) == 2


async def test_disk_short_of_space_alerts_and_deletes_nothing(coda, monkeypatch):
    monkeypatch.setattr(raccolta_disco, "REDIS_CAP_BYTES", 3000)
    monkeypatch.setattr(raccolta_disco, "_free_bytes", lambda path: 40 * 1024**3)  # 40 GB free: under 50, over 20
    r = StreamRedis()
    ids = await _thirty(r)
    stato = await raccolta_disco.gestisci_coda(r, NOON, sessionmaker=None)
    assert _ids(r) + _disk_ids(coda.dir) == ids  # still spilled, nothing deleted
    assert stato["avviso"] is True and any("spazio libero" in m for m in stato["avviso_motivi"])
    assert stato["disco_libero_byte"] == 40 * 1024**3
    assert any("spazio libero" in a for a in coda.alerts)


async def test_no_usable_disk_keeps_everything_in_redis(coda, monkeypatch):
    monkeypatch.setattr(raccolta_disco, "REDIS_CAP_BYTES", 3000)
    monkeypatch.setenv("SMT_RACCOLTA_CODA_DIR", str(coda.dir / "missing"))
    r = StreamRedis()
    ids = await _thirty(r)
    stato = await raccolta_disco.gestisci_coda(r, NOON, sessionmaker=None)
    assert _ids(r) == ids  # nothing deleted from Redis without a place on disk
    assert stato["avviso"] is True and any("disco" in m and "non disponibile" in m for m in stato["avviso_motivi"])


# --- revisione 16/12 (M1, M3, M6) -------------------------------------------------------------------------------------

async def test_a_failed_disk_write_leaves_no_partial_and_keeps_redis(coda, monkeypatch):
    """M1: a write that fails half way (disk full, I/O error) removes its `.partial`; the records stay in Redis."""
    monkeypatch.setattr(raccolta_disco, "REDIS_CAP_BYTES", 3000)
    monkeypatch.setattr(raccolta_job, "PART_BYTES", 2000)

    def full(fd):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(raccolta_disco.os, "fsync", full)
    r = StreamRedis()
    ids = await _thirty(r)
    stato = await raccolta_disco.gestisci_coda(r, NOON, sessionmaker=None)
    assert _ids(r) == ids  # nothing left Redis
    assert not list(coda.dir.iterdir())  # no `.partial` (nor part) left behind
    assert stato["avviso"] is True and any("non disponibile" in m for m in stato["avviso_motivi"])


async def test_the_spill_builds_its_parts_off_the_event_loop(coda, monkeypatch):
    """M3: encoding the records moved to disk (up to SPILL_MAX_BYTES) runs in a thread, not on the worker's loop;
    the spill per pass is bounded to 64 MB."""
    import threading

    assert raccolta_disco.SPILL_MAX_BYTES <= 64 * 1024 * 1024
    monkeypatch.setattr(raccolta_disco, "REDIS_CAP_BYTES", 3000)
    monkeypatch.setattr(raccolta_job, "PART_BYTES", 2000)
    threads = set()
    real = raccolta_job.row_of

    def row_of(entry_id, fields):
        threads.add(threading.current_thread() is threading.main_thread())
        return real(entry_id, fields)
    monkeypatch.setattr(raccolta_job, "row_of", row_of)
    r = StreamRedis()
    ids = await _thirty(r)
    await raccolta_disco.gestisci_coda(r, NOON, sessionmaker=None)
    assert _disk_ids(coda.dir) and _ids(r) + _disk_ids(coda.dir) == ids
    assert threads == {False}


async def test_a_disk_part_refused_for_over_an_hour_is_alerted_once(coda, monkeypatch):
    """M6: a disk part Sestante refuses for good (4xx, not a stop) is still tried every pass; after an hour of
    refusals one Telegram message for that file and an `avviso` on the job's row; confirmed later, it clears."""
    monkeypatch.setattr(raccolta_disco, "REDIS_CAP_BYTES", 3000)
    monkeypatch.setattr(raccolta_job, "PART_BYTES", 2000)
    r = StreamRedis()
    await _thirty(r)
    await raccolta_disco.gestisci_coda(r, NOON, sessionmaker=None)
    r.streams[raccolta.STREAM] = []  # only the disk is left
    names = sorted(f.name for f in coda.dir.glob("*.jsonl"))
    refused = names[0].split("-")[0]
    verdict = {"ok": False}

    def answer(day, part, n):
        if part == refused and not verdict["ok"]:
            return SendResult("rejected", "riga non valida", 400, n)
        return SendResult("confirmed", "ok", 201, n)
    posts = _poster(monkeypatch, answer)
    job = raccolta_job.NeurographRaccoltaJob(_sm(SM_ON), None, r, settings=_settings())

    async def run(at):
        job._clock = lambda: at
        await job.tick()

    await run(NOON)
    await run(NOON + timedelta(minutes=30))
    assert [f.name for f in coda.dir.glob("*.jsonl")] == [names[0]]
    assert sum(p["part"] == refused for p in posts) == 2  # tried at every pass, same rhythm
    assert not coda.alerts and "avviso" not in job.info()
    await run(NOON + timedelta(minutes=61))
    assert len(coda.alerts) == 1 and names[0] in coda.alerts[0] and "riga non valida" in coda.alerts[0]
    assert names[0] in job.info()["avviso"]
    await run(NOON + timedelta(minutes=90))
    assert len(coda.alerts) == 1  # once per file
    assert sum(p["part"] == refused for p in posts) == 4
    verdict["ok"] = True
    await run(NOON + timedelta(minutes=95))
    assert not list(coda.dir.glob("*.jsonl")) and "avviso" not in job.info()


async def test_a_disk_part_that_fails_on_a_server_error_is_not_a_refusal(coda, monkeypatch):
    """M6: a 500 (Sestante's trouble, not a verdict on the file) never alerts as a refused file."""
    monkeypatch.setattr(raccolta_disco, "REDIS_CAP_BYTES", 3000)
    monkeypatch.setattr(raccolta_job, "PART_BYTES", 2000)
    r = StreamRedis()
    await _thirty(r)
    await raccolta_disco.gestisci_coda(r, NOON, sessionmaker=None)
    r.streams[raccolta.STREAM] = []
    _poster(monkeypatch, lambda day, part, n: SendResult("failed", "errore 500", 500, n))
    job = raccolta_job.NeurographRaccoltaJob(_sm(SM_ON), None, r, settings=_settings())
    for minutes in (0, 70, 140):
        job._clock = lambda m=minutes: NOON + timedelta(minutes=m)
        await job.tick()
    assert not coda.alerts and "avviso" not in job.info()


# --- M2 (Matteo 16/12): under 20 GB free the queue stops writing to disk; beyond 4 GB in Redis records are lost ------

async def test_under_20_gb_free_the_newest_beyond_the_cap_are_lost_counted_and_alerted(coda, monkeypatch):
    monkeypatch.setattr(raccolta_disco, "REDIS_CAP_BYTES", 3000)
    monkeypatch.setattr(raccolta_job, "PART_BYTES", 2000)
    free = {"b": 10 * 1024**3}
    monkeypatch.setattr(raccolta_disco, "_free_bytes", lambda path: free["b"])
    r = StreamRedis()
    ids = await _thirty(r)
    stato = await raccolta_disco.gestisci_coda(r, NOON, sessionmaker=None)
    kept = _ids(r)
    lost = ids[len(kept):]
    assert kept == ids[:len(kept)] and lost  # the oldest stay in Redis, the newest beyond the cap are gone
    assert not list(coda.dir.iterdir())  # nothing written to disk
    assert await r.memory_usage(raccolta.STREAM) <= 3000
    per_day = {}
    for i in lost:
        per_day[raccolta_job.day_of(i).isoformat()] = per_day.get(raccolta_job.day_of(i).isoformat(), 0) + 1
    assert stato["disco_fermo"] is True and stato["persi"] == per_day and stato["persi_ora"] == len(lost)
    assert stato["avviso"] is True and raccolta_disco.headers_of(stato)["X-SMT-Coda-Avviso"] == "1"
    crit = [t for t, lv in zip(coda.alerts, coda.levels) if lv == "critical"]
    assert len(crit) == 1 and "20" in crit[0] and "pers" in crit[0]
    # still under 20 GB, more records: counted again, no new critical message
    await _fill(r, [(datetime(2026, 12, 2, 1, 0, i, tzinfo=UTC), "bars") for i in range(10)], dati='"' + "y" * 200 + '"')
    stato = await raccolta_disco.gestisci_coda(r, NOON, sessionmaker=None)
    assert sum(stato["persi"].values()) > len(lost)
    assert [lv for lv in coda.levels].count("critical") == 1
    job = raccolta_job.NeurographRaccoltaJob(_sm({}), None, r, clock=lambda: NOON, settings=_settings())
    await job.tick()
    assert "pers" in job.info()["errore"]
    # above 20 GB again: one message that it resumed, the spill to disk goes on by itself
    free["b"] = 60 * 1024**3  # over 50 too: only the message that it resumed
    n_alerts = len(coda.alerts)
    await _fill(r, [(datetime(2026, 12, 2, 2, 0, i, tzinfo=UTC), "bars") for i in range(10)], dati='"' + "z" * 200 + '"')
    stato = await raccolta_disco.gestisci_coda(r, NOON, sessionmaker=None)
    assert stato["disco_fermo"] is False and list(coda.dir.glob("*.jsonl"))
    assert len(coda.alerts) == n_alerts + 1 and "ripres" in coda.alerts[-1]
    assert stato["persi"]  # the count of what was lost stays, for Sestante
    await job.tick()
    assert "errore" not in job.info()


async def test_under_20_gb_free_but_under_the_cap_nothing_is_lost(coda, monkeypatch):
    monkeypatch.setattr(raccolta_disco, "_free_bytes", lambda path: 10 * 1024**3)
    r = StreamRedis()
    ids = await _thirty(r)
    stato = await raccolta_disco.gestisci_coda(r, NOON, sessionmaker=None)
    assert _ids(r) == ids and stato["persi"] == {} and stato["disco_fermo"] is True
