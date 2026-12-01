"""Phase 2-3 sentiment sources (spec 2026-12-01): the Crypto Fear & Greed index
(alternative.me, attribution), FINRA Reg SHO daily short volume (US symbols, the day files,
holidays and files not yet published), CFTC Commitments of Traders (fixed futures list) and
the Cboe VIX history: parsing on trimmed copies of the real answers, caches, failures."""

from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest
from ds_fakes import MemRedis, Recorder, fixture_json, fixture_text

from smtrading.datasources import cboe, cftc, feargreed, finra
from smtrading.datasources.base import DATA_SOURCES, SourceError


def test_registered():
    assert DATA_SOURCES["feargreed"] is feargreed.FearGreed
    assert DATA_SOURCES["finra"] is finra.Finra
    assert DATA_SOURCES["cftc"] is cftc.Cftc
    assert DATA_SOURCES["cboe"] is cboe.Cboe
    for name in ("feargreed", "finra", "cftc", "cboe"):
        cls = DATA_SOURCES[name]
        assert cls.label and cls.description and cls.capabilities, name


# ---- Fear & Greed ----------------------------------------------------------------------

def test_feargreed_parse():
    rows = feargreed.parse(fixture_json("feargreed_fng.json"))
    assert rows[0] == {"date": "2026-12-01", "value": 12, "classification": "Extreme Fear"}
    assert rows[1]["date"] == "2026-11-30" and rows[1]["value"] == 19
    assert len(rows) == 10
    with pytest.raises(ValueError):
        feargreed.parse({"data": "x"})


async def test_feargreed_index_and_cache():
    rec = Recorder({feargreed.URL: (200, fixture_text("feargreed_fng.json"))})
    redis = MemRedis()
    src = feargreed.FearGreed({}, rec.client(), redis)
    out = await src.index(days=3)
    assert out["value"] == 12 and out["classification"] == "Extreme Fear"
    assert out["date"] == "2026-12-01" and out["previous"] == 19 and out["change"] == -7
    assert [h["date"] for h in out["history"]] == ["2026-12-01", "2026-11-30", "2026-11-29"]
    assert "alternative.me" in out["attribution"] and out["attribution"] == feargreed.ATTRIBUTION
    assert rec.requests[0].url.params["limit"] == str(feargreed.HISTORY)
    await src.index(days=7)
    assert len(rec.requests) == 1  # cached an hour


async def test_feargreed_error_metadata():
    rec = Recorder({feargreed.URL: (200, {"data": [], "metadata": {"error": "boom"}})})
    with pytest.raises(SourceError):
        await feargreed.FearGreed({}, rec.client(), None).index(days=3)


# ---- FINRA -----------------------------------------------------------------------------

@pytest.mark.parametrize(("raw", "want"), [
    ("aapl", "AAPL"), ("BRK.B", "BRK/B"), ("brk-b", "BRK/B"), ("ENI.MI", None),
    ("BTC-USD", None), ("EURUSD=X", None), ("", None), ("BTC/USD", None),
])
def test_finra_symbol(raw, want):
    assert finra.finra_symbol(raw) == want


def test_finra_parse_day():
    rows = finra.parse_day(fixture_text("finra_CNMSshvol20261130.txt"))
    assert rows["AAPL"] == ["8220683.096500", "41897", "14056599.129408"]
    assert "BRK/B" in rows and "Date" not in rows
    with pytest.raises(ValueError):
        finra.parse_day("<Error>AccessDenied</Error>")


def _finra_routes():
    files = {d: fixture_text(f"finra_CNMSshvol{d}.txt") for d in ("20261130", "20261127",
                                                                   "20261125")}

    def answer(request: httpx.Request):
        day = str(request.url).rsplit("CNMSshvol", 1)[1][:8]
        if day in files:
            return httpx.Response(200, text=files[day])
        return httpx.Response(403, text="<Error><Code>AccessDenied</Code></Error>")

    return Recorder({finra.BASE_URL: answer})


NOW = datetime(2026, 12, 1, 14, 0, tzinfo=UTC)  # 09:00 in New York: today not published


async def test_finra_short_volume_skips_holiday_and_unpublished_day():
    rec = _finra_routes()
    redis = MemRedis()
    src = finra.Finra({}, rec.client(), redis)
    out = await src.short_volume("AAPL", days=3, now=NOW)
    assert out["symbol"] == "AAPL"
    assert [d["date"] for d in out["days"]] == ["2026-11-30", "2026-11-27", "2026-11-25"]
    first = out["days"][0]
    assert first["short_volume"] == "8220683" and first["total_volume"] == "14056599"
    assert first["short_exempt_volume"] == "41897" and first["short_ratio"] == "0.585"
    assert out["average_short_ratio"] is not None
    asked = [str(r.url).rsplit("CNMSshvol", 1)[1][:8] for r in rec.requests]
    assert asked == ["20261201", "20261130", "20261127", "20261126", "20261125"]
    assert src.outcome == (True, None)  # a missing file is an answer, not a failure
    n = len(rec.requests)
    out = await src.short_volume("BRK.B", days=2, now=NOW)
    assert out["symbol"] == "BRK/B" and len(out["days"]) == 2
    assert len(rec.requests) == n  # the days (and the missing ones) are cached


async def test_finra_unknown_symbol_and_down():
    src = finra.Finra({}, _finra_routes().client(), MemRedis())
    with pytest.raises(LookupError):
        await src.short_volume("ZZZZQ", days=2, now=NOW)
    down = Recorder({finra.BASE_URL: (503, "busy")})
    with pytest.raises(SourceError) as e:
        await finra.Finra({}, down.client(), None).short_volume("AAPL", days=2, now=NOW)
    assert "FINRA" in str(e.value)


# ---- CFTC ------------------------------------------------------------------------------

async def test_cftc_positions():
    rec = Recorder({cftc.URL: (200, fixture_text("cftc_cot_legacy.json"))})
    redis = MemRedis()
    src = cftc.Cftc({}, rec.client(), redis)
    out = await src.positions()
    assert out["report_date"] == "2026-11-24"
    assert [m["id"] for m in out["markets"]] == [m.id for m in cftc.MARKETS]
    es = next(m for m in out["markets"] if m["id"] == "SP500_EMINI")
    assert es["open_interest"] == 2177354 and es["open_interest_change"] == 80396
    assert es["speculators"] == {"long": 290984, "short": 343230, "net": -52246,
                                 "net_change": 41720, "net_pct_open_interest": "-2.4"}
    assert es["commercials"]["net"] == 1549500 - 1622038
    params = rec.requests[0].url.params
    assert "13874A" in params["$where"] and params["$order"].startswith("report_date")
    await src.positions()
    assert len(rec.requests) == 1  # cached
    assert "CFTC" in cftc.ATTRIBUTION


async def test_cftc_bad_answer():
    rec = Recorder({cftc.URL: (200, {"error": True, "message": "x"})})
    with pytest.raises(SourceError):
        await cftc.Cftc({}, rec.client(), None).positions()


# ---- Cboe VIX --------------------------------------------------------------------------

def test_cboe_parse():
    rows = cboe.parse_csv(fixture_text("cboe_VIX_History.csv"))
    assert rows[0][0] == "2026-11-30" and rows[0][1] == Decimal("21.96")
    assert rows[1][0] == "2026-11-27" and len(rows) == 40
    with pytest.raises(ValueError):
        cboe.parse_csv("<html></html>")


async def test_cboe_vix_and_cache():
    rec = Recorder({cboe.URL: (200, fixture_text("cboe_VIX_History.csv"))})
    redis = MemRedis()
    src = cboe.Cboe({}, rec.client(), redis)
    out = await src.vix(days=3)
    assert out["value"] == "21.96" and out["date"] == "2026-11-30"
    assert out["previous"] == "23.81" and out["change"] == "-1.85"
    assert [c["date"] for c in out["closes"]] == ["2026-11-30", "2026-11-27", "2026-11-26"]
    rng = out["range"]
    assert rng["days"] == 40 and float(rng["low"]) <= 21.96 <= float(rng["high"])
    assert 0 <= rng["percentile"] <= 100
    assert "Cboe" in out["attribution"]
    await src.vix(days=5)
    assert len(rec.requests) == 1
