"""eToro symbols of the catalog's European listings (11/12/2026).

The catalog writes listings the Yahoo way (ASML.AS, NESN.SW, HUSQ-B.ST); eToro's
`internalSymbolFull` differs for some exchanges. Seen on the live market-data `search`
11/12/2026: ASML.NV, HEIA.NV, AALB.NV (Amsterdam); NESN.ZU, NOVN.ZU, ABBN.ZU (SIX);
EDP.LSB, EDPR.LSB next to NOS.LS, GALP.LS (Lisbon); ESSITYB.ST, HUSQB.ST, ELUXB.ST,
INVEB.ST, BEIJb.ST, MAERSKB.CO, CARLB.CO next to ERIC-B.ST, INVE-A.ST (Nordic share
classes). Never reaches the network.
"""

import json
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from smtrading.brokers.etoro_core import (
    ETORO_URL,
    MARKET_DATA_PREFIX,
    find_instrument,
    instrument_cache,
    to_etoro_symbol,
)
from smtrading.brokers.etoro_demo import EtoroDemoAdapter
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.marketdata.providers.etoro import EtoroProvider

CFG = {"api_key": "CANARYAPIKEY0001", "user_key": "CANARYUSERKEY-do-not-use"}

# eToro's listings, as its search returns them (prefix match on `internalSymbolFull`)
LISTED = {
    "ASML": 4244, "ASML.NV": 4509, "ASML.RTH": 14308, "HEIA.NV": 4521, "AALB.NV": 4500,
    "NESN.ZU": 1400, "NOVN.ZU": 2948, "NOVNQ.US": 6346, "ABBN.ZU": 1404, "ABBNY": 2196,
    "ESSITYB.ST": 5848, "INVE-A.ST": 2250, "INVEB.ST": 5854, "INVE": 10348,
    "HUSQB.ST": 5853, "BEIJb.ST": 13764, "ERIC-B.ST": 1990, "MAERSKB.CO": 5569,
    "EDP.LSB": 5755, "EDPR.LSB": 7539, "NOS.LS": 5760, "AZN.L": 2010, "ENEL.MI": 1500,
}


def _query(path: str) -> str:
    return parse_qs(urlsplit(path).query)["internalSymbolFull"][0]


def _search(path: str) -> dict:
    q = _query(path).upper()
    return {"items": [{"instrumentId": iid, "internalSymbolFull": sym,
                       "isCurrentlyTradable": True, "isBuyEnabled": True,
                       "isDelisted": False}
                      for sym, iid in LISTED.items() if sym.upper().startswith(q)]}


class Recorder:
    def __init__(self):
        self.queries: list[str] = []

    async def __call__(self, path: str) -> object:
        assert path.startswith(MARKET_DATA_PREFIX + "search?")
        self.queries.append(_query(path))
        return _search(path)


@pytest.mark.parametrize(("ours", "etoro"), [
    ("ASML.AS", "ASML.NV"), ("HEIA.AS", "HEIA.NV"), ("CSPX.AS", "CSPX.NV"),
    ("NESN.SW", "NESN.ZU"), ("ABBN.SW", "ABBN.ZU"),
    ("ENEL.MI", "ENEL.MI"), ("SAP.DE", "SAP.DE"), ("MC.PA", "MC.PA"),
    ("HUSQ-B.ST", "HUSQ-B.ST"), ("AAPL", "AAPL"), ("BRK-B", "BRK-B"), ("AS", "AS"),
])
def test_to_etoro_symbol(ours, etoro):
    assert to_etoro_symbol(ours) == etoro


@pytest.mark.parametrize(("ours", "iid", "queries"), [
    ("ASML.NV", 4509, ["ASML.NV"]),
    ("NESN.ZU", 1400, ["NESN.ZU"]),
    ("ENEL.MI", 1500, ["ENEL.MI"]),
    ("ERIC-B.ST", 1990, ["ERIC-B.ST"]),  # eToro keeps this dash: one search
    ("HUSQ-B.ST", 5853, ["HUSQ-B.ST", "HUSQ"]),
    ("ESSITY-B.ST", 5848, ["ESSITY-B.ST", "ESSITY"]),
    ("BEIJ-B.ST", 13764, ["BEIJ-B.ST", "BEIJ"]),  # eToro writes BEIJb.ST
    ("INVE-B.ST", 5854, ["INVE-B.ST", "INVE"]),  # never INVE-A.ST or INVE
    ("MAERSK-B.CO", 5569, ["MAERSK-B.CO", "MAERSK"]),
    ("EDP.LSB", 5755, ["EDP.LSB"]),
    ("EDP.LS", 5755, ["EDP.LS", "EDP.LSB"]),  # Lisbon: some listings are .LSB
    ("NOS.LS", 5760, ["NOS.LS"]),
])
async def test_find_instrument(ours, iid, queries):
    rec = Recorder()
    item = await find_instrument(rec, ours)
    assert item is not None and item["instrumentId"] == iid
    assert rec.queries == queries


@pytest.mark.parametrize(("ours", "queries"), [
    ("AZN.ST", ["AZN.ST"]),  # eToro lists only AZN.L: absent, one search
    ("ASML.AS", ["ASML.AS"]),  # find_instrument takes eToro's symbol, not ours
    ("INVE-C.ST", ["INVE-C.ST", "INVE"]),
    ("KRX.IR", ["KRX.IR"]),
])
async def test_find_instrument_absent(ours, queries):
    rec = Recorder()
    assert await find_instrument(rec, ours) is None
    assert rec.queries == queries


# --- the broker adapter -------------------------------------------------------------


def _inst(symbol, ac=AssetClass.eu_equity, cur="EUR", provider_symbols=None):
    return Instrument(symbol=symbol, name=symbol, asset_class=ac, market="X", currency=cur,
                      provider_symbols=provider_symbols or {})


def test_adapter_etoro_symbol_translates_and_keeps_overrides():
    assert EtoroDemoAdapter.etoro_symbol(_inst("ASML.AS")) == "ASML.NV"
    assert EtoroDemoAdapter.etoro_symbol(_inst("NESN.SW", cur="CHF")) == "NESN.ZU"
    assert EtoroDemoAdapter.etoro_symbol(_inst("SAP.DE")) == "SAP.DE"
    assert EtoroDemoAdapter.etoro_symbol(
        _inst("ASML.AS", provider_symbols={"etoro": "ASML"})) == "ASML"
    assert EtoroDemoAdapter.etoro_symbol(
        _inst("BTC-USD", AssetClass.crypto, "USD")) == "BTC"


@pytest.fixture
def clean_caches():
    for scope in ("demo", "real", "data"):
        instrument_cache(scope).clear()
    yield
    for scope in ("demo", "real", "data"):
        instrument_cache(scope).clear()


async def test_adapter_tradability_finds_translated_listings(clean_caches):
    queries: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url).startswith(ETORO_URL)
        if request.url.path.endswith("/search"):
            queries.append(request.url.params["internalSymbolFull"])
            return httpx.Response(200, json=_search(
                request.url.raw_path.decode()))
        if request.url.path.endswith("/eligibility"):
            ids = json.loads(request.content)["instrumentIds"]
            return httpx.Response(200, json={"currency": "usd", "eligibilities": [
                {"instrumentId": i, "allowOpenPosition": True,
                 "allowPartialClosePosition": True,
                 "leverageConfigs": [{"settlementType": "real", "direction": "long",
                                      "leverageValues": [1]}]} for i in ids]})
        raise AssertionError(f"unexpected {request.method} {request.url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        adapter = EtoroDemoAdapter(dict(CFG), http)
        insts = [_inst("ASML.AS"), _inst("NESN.SW", cur="CHF"),
                 _inst("HUSQ-B.ST", cur="SEK"), _inst("AZN.ST", cur="SEK")]
        out = await adapter.tradability(insts)
    assert out["ASML.AS"].tradable and out["NESN.SW"].tradable and out["HUSQ-B.ST"].tradable
    assert out["AZN.ST"].code == "not_found"
    assert queries == ["ASML.NV", "NESN.ZU", "HUSQ-B.ST", "HUSQ", "AZN.ST"]
    reverse = instrument_cache(EtoroDemoAdapter.ENV).reverse
    # positions read back under our catalog symbols
    assert reverse[4509] == "ASML.AS" and reverse[1400] == "NESN.SW"
    assert reverse[5853] == "HUSQ-B.ST"


# --- the market-data provider ---------------------------------------------------------


def test_provider_default_symbol_uses_the_same_translation():
    p = EtoroProvider(dict(CFG), httpx.AsyncClient())
    assert p.map_symbol("ENEL.MI", AssetClass.eu_equity, None) == "ENEL.MI"
    assert p.map_symbol("ASML.AS", AssetClass.eu_equity, "ASML.NV") == "ASML.NV"


async def test_provider_search_uses_the_shared_lookup():
    queries: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        queries.append(request.url.params["internalSymbolFull"])
        return httpx.Response(200, json=_search(request.url.raw_path.decode()))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        p = EtoroProvider(dict(CFG), http)
        item = await p._search("HUSQ-B.ST")
    assert item is not None and item["instrumentId"] == 5853
    assert queries == ["HUSQ-B.ST", "HUSQ"]
