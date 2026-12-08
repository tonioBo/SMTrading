"""The `alpaca_options` market-data provider (spec opzioni §2), Alpaca faked with
httpx.MockTransport."""

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest

from smtrading.engine.pricing import GHOST_BOOK_PROVIDERS
from smtrading.instruments.models import AssetClass
from smtrading.marketdata.providers.alpaca_options import (
    DATA_URL,
    AlpacaOptionsProvider,
    OptionsFeedRefused,
)
from smtrading.marketdata.registry import PROVIDERS
from smtrading.marketdata.types import Capability

D = Decimal
SYMS = [f"AAPL270115C{(100 + i) * 1000:08d}" for i in range(250)]


def _provider(handler, **config):
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return AlpacaOptionsProvider({"key_id": "K", "secret_key": "S", **config}, http)


def _quote(sym):
    return {"ap": 2.4, "as": 10, "bp": 2.3, "bs": 5, "t": "2026-12-08T15:00:00.123456789Z"}


async def test_quotes_batched_by_100():
    calls = []

    def handler(req: httpx.Request):
        calls.append(req)
        syms = req.url.params["symbols"].split(",")
        assert len(syms) <= 100 and req.url.params["feed"] == "indicative"
        if req.url.path.endswith("/quotes/latest"):
            return httpx.Response(200, json={"quotes": {s: _quote(s) for s in syms}})
        return httpx.Response(200, json={"trades": {syms[0]: {"p": 2.35, "t": "2026-12-08T14:00:00Z"}}})

    p = _provider(handler)
    items = [(s, s) for s in SYMS]
    got = await p.get_quotes(items)
    assert len(got) == 250 and len(calls) == 6  # 3 chunks × (quotes + trades)
    assert p.quote_cost(items) == 6 and p.quote_batch_max == 100
    q = got[SYMS[0]]
    assert q.bid == D("2.3") and q.ask == D("2.4") and q.last == D("2.35")
    assert q.provider == "alpaca_options"
    assert got[SYMS[1]].last is None  # no trade: never invented
    assert all(str(c.url).startswith(DATA_URL + "/v1beta1/options/") for c in calls)


def _snapshot(with_greeks: bool):
    snap = {"latestQuote": {"ap": 5.1, "bp": 4.9, "t": "2026-12-08T15:00:00Z"},
            "latestTrade": {"p": 5.0, "t": "2026-12-08T14:59:00Z"}}
    if with_greeks:
        snap["greeks"] = {"delta": 0.52, "gamma": 0.03, "theta": -0.08, "vega": 0.2, "rho": 0.05}
        snap["impliedVolatility"] = 0.31
    return snap


async def test_snapshot_parsing_with_and_without_greeks():
    a, b = "AAPL270115C00200000", "AAPL270115C00300000"

    def handler(req):
        assert req.url.path == "/v1beta1/options/snapshots/AAPL"
        assert req.url.params["expiration_date"] == "2027-01-15"
        assert req.url.params["type"] == "call"
        return httpx.Response(200, json={"snapshots": {a: _snapshot(True), b: _snapshot(False)},
                                         "next_page_token": None})

    rows = await _provider(handler).chain_snapshots(
        "AAPL", expiry=date(2027, 1, 15), right="call")
    by = {r.symbol: r for r in rows}
    assert by[a].delta == D("0.52") and by[a].iv == D("0.31") and by[a].bid == D("4.9")
    assert by[b].delta is None and by[b].iv is None and by[b].last == D("5.0")
    assert by[a].feed == "indicative"


async def test_feed_from_config():
    seen = []

    def handler(req):
        seen.append(req.url.params.get("feed"))
        return httpx.Response(200, json={"quotes": {}, "trades": {}, "snapshots": {}})

    await _provider(handler, feed="opra").get_quotes([(SYMS[0], SYMS[0])])
    await _provider(handler).chain_snapshots("AAPL", expiry=date(2027, 1, 15))
    assert seen == ["opra", "opra", "indicative"]


async def test_pages_followed_and_capped():
    pages = []

    def handler(req):
        token = req.url.params.get("page_token")
        pages.append(token)
        n = int(token or 0) + 1
        if req.url.path.endswith("/contracts"):
            row = {"symbol": f"AAPL270115C{n:08d}", "expiration_date": "2027-01-15",
                   "type": "call", "strike_price": str(n / 1000), "tradable": True,
                   "open_interest": "5", "ppind": True, "underlying_symbol": "AAPL",
                   "multiplier": "100", "size": "100"}
            return httpx.Response(200, json={"option_contracts": [row], "next_page_token": str(n)})
        return httpx.Response(200, json={"snapshots": {f"S{n}": _snapshot(False)},
                                         "next_page_token": str(n)})

    p = _provider(handler)
    rows = await p.list_contracts("AAPL", expiry_gte=date(2026, 12, 15),
                                  expiry_lte=date(2027, 2, 1))
    assert len(rows) == 10 and pages[:2] == [None, "1"]  # capped at 10 pages
    assert rows[0].expiry == date(2027, 1, 15) and rows[0].right == "call"
    pages.clear()
    snaps = await p.chain_snapshots("AAPL", expiry=date(2027, 1, 15))
    assert len(snaps) == 10 and len(pages) == 10


async def test_opra_403_reported_as_feed_refused():
    def handler(req):
        return httpx.Response(403, json={"message": "OPRA agreement is not signed"})

    with pytest.raises(OptionsFeedRefused, match="OPRA agreement is not signed"):
        await _provider(handler, feed="opra").get_quotes([(SYMS[0], SYMS[0])])


def test_not_a_ghost_book_provider():
    assert "alpaca_options" not in GHOST_BOOK_PROVIDERS
    cls = PROVIDERS["alpaca_options"]
    assert cls.capabilities == frozenset({Capability.quote})
    assert cls.asset_classes == frozenset({AssetClass.us_option})
    assert cls.default_rate_limit_per_min == 30


async def test_disabled_connector_never_called(monkeypatch):
    """The router never builds a slot for alpaca_options while the system switch is off,
    even with the connector enabled."""
    from smtrading.connectors.models import Connector
    from smtrading.marketdata import router as router_mod
    from smtrading.options import switch

    async def priorities(_s, _ac, _cap):
        return ["alpaca_options"]

    async def overrides(_s):
        return {}

    class Session:
        async def get(self, _cls, name):
            return Connector(name=name, enabled=True, rate_limit_per_min=None)

        async def scalar(self, _stmt):
            return self.switch

    monkeypatch.setattr(router_mod, "get_priorities", priorities)
    monkeypatch.setattr(router_mod.quota, "load_overrides", overrides)
    r = router_mod.MarketDataRouter(None, SimpleNamespace(), httpx.AsyncClient())

    async def no_demote(slots):
        return slots

    monkeypatch.setattr(r, "_demote", no_demote)
    s = Session()
    for state, expected in (({"on": False}, 0), ({"on": True}, 1)):
        switch.invalidate_options_switch()
        s.switch = state
        slots = await r._slots(s, AssetClass.us_option, Capability.quote)
        assert len(slots) == expected
    switch.invalidate_options_switch()
