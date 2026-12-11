"""eToro's own prices of a link's positions («prezzo eToro», 11/12/2026): captured from
the account reads that already happen (GET pnl), never from a request of their own;
read back only when fresh. Never reaches the network."""

import json
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest

from smtrading.brokers import etoro_marks
from smtrading.brokers.etoro_core import instrument_cache
from smtrading.brokers.etoro_demo import EtoroDemoAdapter

D = Decimal
CFG = {"api_key": "CANARYAPIKEY0001", "user_key": "CANARYUSERKEY-do-not-use"}
NOW = datetime(2026, 12, 11, 21, 0, tzinfo=UTC)
LINK = uuid.UUID("11111111-2222-3333-4444-555555555555")


class FakeRedis:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.fail = False

    async def set(self, key, value, ex=None):
        if self.fail:
            raise ConnectionError("redis down")
        self.data[key] = value

    async def get(self, key):
        if self.fail:
            raise ConnectionError("redis down")
        v = self.data.get(key)
        return None if v is None else v.encode()


def _pos(iid, rate, *, units="2", conv="1.17", ts="2026-12-11T20:59:30Z"):
    return {"positionID": iid * 10, "instrumentID": iid, "isBuy": True, "units": units,
            "leverage": 1, "settlementTypeID": 1, "mirrorID": 0,
            "unrealizedPnL": {"closeRate": rate, "closeConversionRate": conv,
                              "timestamp": ts}}


def test_extract_maps_instruments_and_drops_invalid_rates():
    reverse = {1: "XDWH.DE", 2: "XDWS.DE", 3: "BAD.DE", 4: "ZERO.DE", 5: "NAN.DE",
               6: "NONE.DE"}
    positions = [_pos(1, 61.73), _pos(1, 61.73, units="1"), _pos(2, "54.69"),
                 _pos(3, "abc"), _pos(4, 0), _pos(5, "NaN"),
                 {"instrumentID": 6, "isBuy": True},  # no unrealizedPnL
                 _pos(99, 10),  # not mapped: never a guess
                 "garbage"]
    marks = etoro_marks.extract(positions, reverse)
    assert set(marks) == {"XDWH.DE", "XDWS.DE"}
    assert D(marks["XDWH.DE"]["rate"]) == D("61.73")
    assert D(marks["XDWS.DE"]["rate"]) == D("54.69")
    assert marks["XDWS.DE"]["ts"] == "2026-12-11T20:59:30Z"


def test_extract_refuses_negative_and_infinite():
    marks = etoro_marks.extract([_pos(1, -3), _pos(2, "Infinity")], {1: "A", 2: "B"})
    assert marks == {}


async def test_record_then_fresh_reads_back_within_the_bound():
    r = FakeRedis()
    await etoro_marks.record(LINK, {"XDWH.DE": {"rate": "61.73", "ts": None}},
                             read_at=NOW, redis=r)
    got = await etoro_marks.fresh(r, LINK, now=NOW + timedelta(minutes=14))
    assert got == {"XDWH.DE": D("61.73")}


async def test_fresh_drops_a_stale_read():
    r = FakeRedis()
    await etoro_marks.record(LINK, {"XDWH.DE": {"rate": "61.73", "ts": None}},
                             read_at=NOW, redis=r)
    later = NOW + timedelta(seconds=etoro_marks.MAX_AGE_S + 1)
    assert await etoro_marks.fresh(r, LINK, now=later) == {}


async def test_fresh_is_empty_without_redis_on_errors_and_for_another_link():
    r = FakeRedis()
    await etoro_marks.record(LINK, {"XDWH.DE": {"rate": "61.73", "ts": None}},
                             read_at=NOW, redis=r)
    assert await etoro_marks.fresh(None, LINK, now=NOW) == {}
    assert await etoro_marks.fresh(r, None, now=NOW) == {}
    assert await etoro_marks.fresh(r, uuid.uuid4(), now=NOW) == {}
    r.data[etoro_marks.key(LINK)] = "not json"
    assert await etoro_marks.fresh(r, LINK, now=NOW) == {}
    r.data[etoro_marks.key(LINK)] = json.dumps(
        {"read_at": NOW.isoformat(), "marks": {"X": {"rate": "-1"}, "Y": {"rate": "zz"}}})
    assert await etoro_marks.fresh(r, LINK, now=NOW) == {}
    r.fail = True
    assert await etoro_marks.fresh(r, LINK, now=NOW) == {}


async def test_record_never_raises():
    r = FakeRedis()
    r.fail = True
    await etoro_marks.record(LINK, {"A": {"rate": "1", "ts": None}}, read_at=NOW, redis=r)
    await etoro_marks.record(LINK, {"A": {"rate": "1", "ts": None}}, read_at=NOW,
                             redis=None)  # nothing installed: nothing done


def test_usable_only_near_the_market_mark():
    assert etoro_marks.usable(D("61.73"), D("61.705"))
    assert not etoro_marks.usable(D("6173"), D("61.705"))  # a unit mismatch (pence…)
    assert not etoro_marks.usable(D("40"), D("61.705"))
    assert not etoro_marks.usable(D("61.73"), D(0))


# --- the adapter's existing account read writes the cache, with no request of its own ---


@pytest.fixture
def installed():
    r = FakeRedis()
    etoro_marks.install(r)
    yield r
    etoro_marks.install(None)


async def test_account_read_records_the_rates_with_no_extra_request(installed):
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(f"{request.method} {request.url.path}")
        assert request.url.path.endswith("/pnl"), request.url.path
        return httpx.Response(200, json={"clientPortfolio": {
            "credit": 46.8, "accountCurrencyId": 1, "orders": [], "ordersForOpen": [],
            "ordersForClose": [], "mirrors": [],
            "positions": [_pos(901, 61.73), _pos(902, 54.69), _pos(903, 9.9)]}})

    instrument_cache(EtoroDemoAdapter.ENV).reverse.update({901: "XDWH.DE", 902: "XDWS.DE"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        adapter = EtoroDemoAdapter(dict(CFG), http)
        adapter.link_id = LINK
        await adapter.get_account()
        await adapter.positions_after_account()  # the account's positions: no request
    assert requests == ["GET /api/v1/trading/info/demo/pnl"]
    got = await etoro_marks.fresh(installed, LINK)
    assert got == {"XDWH.DE": D("61.73"), "XDWS.DE": D("54.69")}


async def test_account_read_without_a_link_id_records_nothing(installed):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"clientPortfolio": {
            "credit": 46.8, "accountCurrencyId": 1, "orders": [], "ordersForOpen": [],
            "ordersForClose": [], "mirrors": [], "positions": [_pos(901, 61.73)]}})

    instrument_cache(EtoroDemoAdapter.ENV).reverse[901] = "XDWH.DE"
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        adapter = EtoroDemoAdapter(dict(CFG), http)
        await adapter.get_positions()
    assert installed.data == {}


async def test_a_cache_failure_never_breaks_the_account_read(installed):
    installed.fail = True

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"clientPortfolio": {
            "credit": 46.8, "accountCurrencyId": 1, "orders": [], "ordersForOpen": [],
            "ordersForClose": [], "mirrors": [], "positions": [_pos(901, 61.73)]}})

    instrument_cache(EtoroDemoAdapter.ENV).reverse[901] = "XDWH.DE"
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        adapter = EtoroDemoAdapter(dict(CFG), http)
        adapter.link_id = LINK
        assert await adapter.get_positions() == {"XDWH.DE": D(2)}


async def test_a_slow_redis_never_blocks_the_read(monkeypatch):
    import asyncio
    import time

    class Slow(FakeRedis):
        async def set(self, key, value, ex=None):
            await asyncio.sleep(5)

        async def get(self, key):
            await asyncio.sleep(5)

    monkeypatch.setattr(etoro_marks, "REDIS_TIMEOUT_S", 0.05)
    r = Slow()
    t = time.monotonic()
    await etoro_marks.record(LINK, {"A": {"rate": "1", "ts": None}}, read_at=NOW, redis=r)
    assert await etoro_marks.fresh(r, LINK, now=NOW) == {}
    assert time.monotonic() - t < 1
