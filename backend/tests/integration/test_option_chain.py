"""Chains and expirations (spec opzioni §2): on demand only, cached, counted against the
alpaca_options budget, refused while the switch is off."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest
import redis.asyncio as aioredis

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.connectors.service import update_connector
from smtrading.engine.quotesource import FakeQuoteSource
from smtrading.options import chain as chain_mod
from smtrading.options import switch
from smtrading.seed import run_seed

D = Decimal
NOW = datetime(2026, 12, 8, 16, 0, tzinfo=UTC)
EXPIRY = "2027-01-15"


def _sym(right: str, strike: int) -> str:
    return f"AAPL270115{'C' if right == 'call' else 'P'}{strike * 1000:08d}"


class FakeAlpaca:
    def __init__(self):
        self.calls: list[str] = []

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.calls.append(req.url.path)
        strikes = range(150, 255, 5)
        if req.url.path == "/v2/options/contracts":
            rows = [{"symbol": _sym(r, k), "expiration_date": e, "type": r,
                     "strike_price": str(k), "underlying_symbol": "AAPL", "tradable": True,
                     "open_interest": str(k), "ppind": True, "multiplier": "100", "size": "100"}
                    for e in (EXPIRY, "2027-02-19") for r in ("call", "put") for k in strikes
                    if req.url.params.get("type") in (None, r)]
            return httpx.Response(200, json={"option_contracts": rows, "next_page_token": None})
        if req.url.path == "/v1beta1/options/snapshots/AAPL":
            snaps = {}
            for r in ("call", "put"):
                if req.url.params.get("type") not in (None, r):
                    continue
                for k in strikes:
                    snap = {"latestQuote": {"bp": 4.0, "ap": 4.2, "t": "2026-12-08T15:59:00Z"}}
                    if k != 200:  # the ATM strike without greeks: computed
                        snap["greeks"] = {"delta": 0.5, "gamma": 0.02, "theta": -0.05,
                                          "vega": 0.3, "rho": 0.1}
                        snap["impliedVolatility"] = 0.3
                    snaps[_sym(r, k)] = snap
            return httpx.Response(200, json={"snapshots": snaps, "next_page_token": None})
        return httpx.Response(404, json={})


@pytest.fixture(autouse=True)
def _switch_cache():
    switch.invalidate_options_switch()
    yield
    switch.invalidate_options_switch()


@pytest.fixture
async def ctx(db_session, migrated_db, redis_url, monkeypatch):
    monkeypatch.setenv("SMT_DATABASE_URL", migrated_db)
    monkeypatch.setenv("SMT_REDIS_URL", redis_url)
    monkeypatch.setenv("SMT_ADMIN_EMAIL", "admin@example.com")
    monkeypatch.setenv("SMT_ADMIN_PASSWORD", "test-password")
    monkeypatch.setenv("SMT_MASTER_KEY", "test-master-key")
    from smtrading.common.config import get_settings

    get_settings.cache_clear()
    await run_seed(db_session)
    await update_connector(db_session, "alpaca", config={"key_id": "K", "secret_key": "S"})
    await update_connector(db_session, "alpaca_options", enabled=True)
    redis = aioredis.from_url(redis_url, decode_responses=True)
    fake = FakeAlpaca()
    qs = FakeQuoteSource()
    qs.set_quote("AAPL", D("199.90"), D("200.10"), D("200.00"))
    c = chain_mod.ChainCtx(session=db_session, redis=redis,
                           http=httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)),
                           quotes=qs, now=NOW, cache_prefix=f"t{uuid.uuid4().hex[:6]}")
    yield c, fake
    await redis.aclose()


async def test_chain_refused_when_off(ctx):
    c, fake = ctx
    for call in (chain_mod.expirations(c, "AAPL"),
                 chain_mod.chain(c, "AAPL", EXPIRY)):
        with pytest.raises(SMTError) as e:
            await call
        assert e.value.code == ErrorCode.OPTIONS_DISABLED
    assert fake.calls == []


async def test_expirations_cached_per_day(ctx):
    c, fake = ctx
    await switch.set_options_switch(c.session, on=True, actor="t")
    got = await chain_mod.expirations(c, "AAPL")
    assert [e["date"] for e in got] == [EXPIRY, "2027-02-19"]
    assert got[0]["dte"] == 38
    n = len(fake.calls)
    assert await chain_mod.expirations(c, "AAPL") == got and len(fake.calls) == n
    keys = await c.redis.keys(f"{c.cache_prefix}opt:exp:AAPL:2026-12-08")
    assert keys and 0 < await c.redis.ttl(keys[0]) <= 12 * 3600


async def test_chain_cached_60s(ctx):
    c, fake = ctx
    await switch.set_options_switch(c.session, on=True, actor="t")
    first = await chain_mod.chain(c, "AAPL", EXPIRY, strikes_around=2)
    n = len(fake.calls)
    assert await chain_mod.chain(c, "AAPL", EXPIRY, strikes_around=2) == first
    assert len(fake.calls) == n
    keys = await c.redis.keys(f"{c.cache_prefix}opt:chain:AAPL:*")
    assert keys and 0 < await c.redis.ttl(keys[0]) <= 60
    assert [r["strike"] for r in first["rows"]] == ["190", "195", "200", "205", "210"]
    assert first["spot"] == "200" and first["indicative"] is True
    assert first["feed"] == "indicative" and first["dte"] == 38
    # each Alpaca request counted against the connector's budget
    from smtrading.marketdata import quota

    used = await quota.usage(c.redis, ["alpaca_options"])
    assert used["alpaca_options"].day >= n


async def test_missing_greeks_computed_and_marked(ctx):
    c, _ = ctx
    await switch.set_options_switch(c.session, on=True, actor="t")
    got = await chain_mod.chain(c, "AAPL", EXPIRY, right="call", strikes_around=1)
    by = {r["strike"]: r["call"] for r in got["rows"]}
    assert by["200"]["greeks_source"] == "calcolate"
    assert by["200"]["iv"] is not None and by["200"]["delta"] is not None
    assert by["195"]["greeks_source"] == "alpaca" and by["195"]["delta"] == "0.5"
    assert by["195"]["open_interest"] == 195 and by["195"]["itm"] is True
    assert by["205"]["itm"] is False and all(r["put"] is None for r in got["rows"])
    assert by["200"]["mid"] == "4.1" and by["200"]["spread_pct"] == "4.88"
