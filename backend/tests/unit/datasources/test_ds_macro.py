"""FRED (US, with a key) and the ECB Data Portal (euro area, no key): the fixed series
lists, parsing, derived spreads, attributions, «non configurato» without the key, the key
never in an error."""

import httpx
import pytest
from ds_fakes import MemRedis, Recorder, fixture_json, fixture_text

from smtrading.datasources import base, ecb, fred
from smtrading.datasources.base import DATA_SOURCES, NotConfigured, SourceError, series_item

KEY = "abcdef0123456789abcdef0123456789"


def test_registered():
    assert DATA_SOURCES["fred"] is fred.Fred and DATA_SOURCES["ecb"] is ecb.Ecb


def test_series_item():
    from decimal import Decimal as D
    item = series_item("X", "Nome", "%", "mensile", [("2026-10", D(4)), ("2026-09", D("3.8"))])
    assert item == {"id": "X", "name": "Nome", "unit": "%", "frequency": "mensile",
                    "value": "4", "date": "2026-10", "previous": "3.8",
                    "previous_date": "2026-09", "change": "0.2"}
    assert series_item("X", "n", "%", "f", [])["value"] is None


# ---- FRED ------------------------------------------------------------------------------

def test_fred_list_is_fixed_and_free_of_third_party_rights():
    ids = [s.id for s in fred.SERIES]
    assert ids == ["DFF", "DGS2", "DGS10", "T10Y2Y", "T10YIE", "CPIAUCSL", "CPILFESL",
                   "UNRATE", "PAYEMS", "ICSA", "STLFSI4"]
    assert not set(ids) & set(fred.EXCLUDED)
    assert {"VIXCLS", "BAMLH0A0HYM2", "BAA10Y"} <= set(fred.EXCLUDED)
    assert "not endorsed or certified by the Federal Reserve Bank of St. Louis" in fred.ATTRIBUTION


def test_fred_parse_skips_missing_values():
    obs = fred.parse_observations(fixture_json("fred_observations_DGS10.json"))
    assert [d for d, _ in obs] == ["2026-11-26", "2026-11-25", "2026-11-24"]


async def test_fred_without_key_is_not_configured():
    rec = Recorder({})
    src = fred.Fred({}, rec.client(), MemRedis())
    with pytest.raises(NotConfigured) as e:
        await src.snapshot()
    assert "SMT_FRED_API_KEY" in str(e.value)
    with pytest.raises(NotConfigured):
        await src.health_check()
    assert rec.requests == []


async def test_fred_snapshot_and_cache():
    body = fixture_text("fred_observations_DGS10.json")
    rec = Recorder({fred.OBSERVATIONS_URL: (200, body)})
    redis = MemRedis()
    src = fred.Fred({"api_key": KEY}, rec.client(), redis)
    out = await src.snapshot()
    assert [s["id"] for s in out] == [s.id for s in fred.SERIES]
    dgs10 = next(s for s in out if s["id"] == "DGS10")
    assert dgs10["value"] == "4.02" and dgs10["date"] == "2026-11-26"
    assert dgs10["previous"] == "4.06" and dgs10["change"] == "-0.04"
    first = rec.requests[0].url.params
    assert first["api_key"] == KEY and first["file_type"] == "json" and first["sort_order"] == "desc"
    cpi = next(r for r in rec.requests if r.url.params["series_id"] == "CPIAUCSL")
    assert cpi.url.params["units"] == "pc1"
    n = len(rec.requests)
    assert n == len(fred.SERIES)
    await src.snapshot()
    assert len(rec.requests) == n  # cached


async def test_fred_bad_key_stops_and_never_shows_the_key():
    rec = Recorder({fred.OBSERVATIONS_URL: (400, {"error_code": 400,
                                                  "error_message": f"Bad api_key {KEY}"})})
    src = fred.Fred({"api_key": KEY}, rec.client(), MemRedis())
    with pytest.raises(SourceError) as e:
        await src.snapshot()
    # a key problem: no point asking the other series (only those already in flight)
    assert len(rec.requests) <= base.CONCURRENCY
    assert KEY not in str(e.value) and "400" in str(e.value)
    assert KEY not in str(src.outcome)


async def test_fred_one_series_down_others_kept():
    good = fixture_text("fred_observations_DGS10.json")

    def answer(request: httpx.Request):
        if request.url.params["series_id"] == "ICSA":
            return httpx.Response(500, text="oops")
        return httpx.Response(200, text=good)

    src = fred.Fred({"api_key": KEY}, Recorder({fred.OBSERVATIONS_URL: answer}).client(), None)
    out = await src.snapshot()
    icsa = next(s for s in out if s["id"] == "ICSA")
    assert icsa["value"] is None and icsa["error"] == "non disponibile"
    assert next(s for s in out if s["id"] == "DGS2")["value"] == "4.02"


# ---- ECB -------------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _ecb_no_waits(monkeypatch):
    monkeypatch.setattr(ecb, "MIN_INTERVAL_S", 0.0)
    monkeypatch.setattr(ecb, "RETRY_WAITS_S", (0.0, 0.0))
    monkeypatch.setattr(ecb.Ecb, "_next_slot", 0.0)


def _ecb_routes(**over):
    files = {"FM": "ecb_key_rates.csv", "EST": "ecb_estr.csv", "YC": "ecb_yield_curve.csv",
             "IRS": "ecb_long_rates.csv", "HICP": "ecb_hicp.csv"}
    routes = {f"{ecb.BASE_URL}/{flow}/": (200, fixture_text(name)) for flow, name in files.items()}
    routes.update({f"{ecb.BASE_URL}/{k}/": v for k, v in over.items()})
    return Recorder(routes)


def test_ecb_parse_csv():
    rows = ecb.parse_csv(fixture_text("ecb_key_rates.csv"))
    assert rows["FM.D.U2.EUR.4F.KR.DFR.LEV"][0][0] == "2026-12-01"
    assert str(rows["FM.D.U2.EUR.4F.KR.DFR.LEV"][0][1]) == "2.5"
    with pytest.raises(ValueError):
        ecb.parse_csv("<html>no</html>")


async def test_ecb_snapshot():
    rec = _ecb_routes()
    redis = MemRedis()
    src = ecb.Ecb({}, rec.client(), redis)
    out = await src.snapshot()
    by = {s["id"]: s for s in out}
    assert by["ECB_DFR"]["value"] == "2.50" and by["ECB_DFR"]["date"] == "2026-12-01"
    assert by["ECB_MRO"]["value"] == "2.65" and by["ECB_MLF"]["value"] == "2.90"
    assert by["ESTR"]["value"] == "2.443" and by["ESTR"]["change"] == "-0.002"
    assert by["EA_AAA_10Y"]["value"] == "3.305" and by["EA_AAA_2Y"]["value"] == "3.016"
    assert by["EA_AAA_10Y_2Y"]["value"] == "0.289"
    assert by["IT_10Y"]["value"] == "4.680" and by["DE_10Y"]["value"] == "3.416"
    assert by["IT_DE_10Y"]["value"] == "1.264" and by["IT_DE_10Y"]["date"] == "2026-10"
    assert by["IT_DE_10Y"]["previous"] == "0.889" and by["IT_DE_10Y"]["change"] == "0.375"
    assert by["EA_HICP"]["value"] == "4.0" and by["EA_HICP_CORE"]["value"] == "2.6"
    assert by["EA_HICP"]["date"] == "2026-10"
    assert [s["id"] for s in out] == [s.id for s in ecb.SERIES]
    assert all("lastNObservations=2" in str(r.url) and "format=csvdata" in str(r.url)
               for r in rec.requests)
    assert len(rec.requests) == len(ecb.GROUPS)
    await src.snapshot()
    assert len(rec.requests) == len(ecb.GROUPS)  # cached
    assert "ECB" in ecb.ATTRIBUTION


async def test_ecb_partial_and_total_failure():
    rec = _ecb_routes(IRS=(503, "busy"))
    out = await ecb.Ecb({}, rec.client(), None).snapshot()
    by = {s["id"]: s for s in out}
    assert by["IT_10Y"]["value"] is None and by["IT_10Y"]["error"] == "non disponibile"
    assert by["IT_DE_10Y"]["value"] is None
    assert by["ECB_DFR"]["value"] == "2.50"
    down = Recorder({ecb.BASE_URL: (503, "busy")})
    src = ecb.Ecb({}, down.client(), None)
    with pytest.raises(SourceError) as e:
        await src.snapshot()
    assert "BCE" in str(e.value)


async def test_ecb_503_tried_again_and_cleared():
    """04/12: the ECB's firewall answers an instant 503 to close requests; a later answer
    counts, and the connector is not left «in errore»."""
    calls = {"n": 0}

    def flaky(request):
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(503, text="<html>busy</html>")
        return httpx.Response(200, text=fixture_text("ecb_long_rates.csv"))

    rec = _ecb_routes(IRS=flaky)
    src = ecb.Ecb({}, rec.client(), None)
    out = await src.snapshot()
    by = {s["id"]: s for s in out}
    assert by["IT_10Y"]["value"] == "4.680" and calls["n"] == 3
    assert src.outcome == (True, None)


async def test_ecb_503_gives_up_after_the_retries():
    rec = _ecb_routes(IRS=(503, "busy"))
    src = ecb.Ecb({}, rec.client(), None)
    await src.snapshot()
    irs = [r for r in rec.requests if "/IRS/" in str(r.url)]
    assert len(irs) == 1 + len(ecb.RETRY_WAITS_S)
    assert src.outcome == (False, "HTTP 503")


async def test_ecb_requests_are_spaced(monkeypatch):
    monkeypatch.setattr(ecb, "MIN_INTERVAL_S", 0.05)
    waits = []

    async def fake_sleep(s):
        waits.append(s)

    monkeypatch.setattr(ecb.asyncio, "sleep", fake_sleep)
    await ecb.Ecb({}, _ecb_routes().client(), None).snapshot()
    assert len(waits) >= len(ecb.GROUPS) - 1 and all(w > 0 for w in waits)


async def test_ecb_waits_longer_than_the_other_sources():
    """04/12: the portal took 26 s for the inflation group; with the 15 s of the other sources
    the read failed (ReadTimeout) and the connector stayed «in errore»."""
    seen = []

    class Http:
        async def get(self, url, *, params=None, headers=None, timeout=None):
            seen.append(timeout)
            return httpx.Response(200, text=fixture_text("ecb_long_rates.csv"),
                                  request=httpx.Request("GET", url))

    await ecb.Ecb({}, Http(), None)._get(f"{ecb.BASE_URL}/IRS/x")
    await fred.Fred({"api_key": KEY}, Http(), None)._get("https://example.invalid/fred")
    assert seen == [ecb.TIMEOUT_S, base.TIMEOUT_S]
    assert ecb.TIMEOUT_S > 30 > base.TIMEOUT_S


async def test_ecb_quick_connection_error_tried_again():
    calls = {"n": 0}

    def flaky(request):
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("reset", request=request)
        return httpx.Response(200, text=fixture_text("ecb_estr.csv"))

    rec = _ecb_routes(EST=flaky)
    src = ecb.Ecb({}, rec.client(), None)
    await src.health_check()
    assert calls["n"] == 2 and src.outcome == (True, None)


async def test_ecb_dropped_connection_tried_again(monkeypatch):
    """04/12 10:55: «RemoteProtocolError» (the ECB closed the connection with no answer,
    after more than QUICK_FAIL_S) left the connector in error: it is tried again."""
    calls = {"n": 0}
    real = ecb.time.monotonic
    clock = {"t": 1000.0}

    def slow_clock():
        return clock["t"]

    def dropped(request):
        calls["n"] += 1
        if calls["n"] == 1:
            clock["t"] += 10  # the server held the connection, then closed it
            raise httpx.RemoteProtocolError("Server disconnected without sending a response.")
        return httpx.Response(200, text=fixture_text("ecb_long_rates.csv"))

    monkeypatch.setattr(ecb.time, "monotonic", slow_clock)
    src = ecb.Ecb({}, _ecb_routes(IRS=dropped).client(), None)
    out = await src.snapshot()
    monkeypatch.setattr(ecb.time, "monotonic", real)
    by = {s["id"]: s for s in out}
    assert by["IT_10Y"]["value"] == "4.680" and calls["n"] == 2
    assert src.outcome == (True, None)


async def test_ecb_timeout_is_not_tried_again(monkeypatch):
    clock = {"t": 1000.0}
    monkeypatch.setattr(ecb.time, "monotonic", lambda: clock["t"])

    def slow(request):
        clock["t"] += 45  # the whole time limit spent
        raise httpx.ReadTimeout("timed out")

    rec = _ecb_routes(IRS=slow)
    src = ecb.Ecb({}, rec.client(), None)
    await src.snapshot()
    assert len([r for r in rec.requests if "/IRS/" in str(r.url)]) == 1
