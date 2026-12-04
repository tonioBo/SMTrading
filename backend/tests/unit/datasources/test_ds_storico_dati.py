"""«Storico dei dati»: every source hands what it really read to the history (write-through), the cached reads do
not hand it again, and the macro sources read their past for the night backfill."""

import pytest
from ds_fakes import MemRedis, Recorder, fixture_json, fixture_text

from smtrading.datasources import (
    cboe,
    cftc,
    ecb,
    eurostat,
    feargreed,
    forexfactory,
    fred,
    gdelt,
    polymarket,
    sec_edgar,
)
from smtrading.storico import dati_jobs, runtime
from smtrading.storico.dati import DataWriter

KEY = "abcdef0123456789abcdef0123456789"


class Rt:
    def __init__(self):
        self.dati = DataWriter(lambda: None, flush_s=3600)

    def kinds(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for kind, _, _ in self.dati._q:
            out[kind] = out.get(kind, 0) + 1
        return out

    def rows(self, kind):
        return [r for k, _, r in self.dati._q if k == kind]


@pytest.fixture
def rt(monkeypatch):
    r = Rt()
    monkeypatch.setattr(runtime, "_rt", r)
    monkeypatch.setattr(ecb, "MIN_INTERVAL_S", 0.0)
    monkeypatch.setattr(ecb, "RETRY_WAITS_S", (0.0, 0.0))
    monkeypatch.setattr(ecb.Ecb, "_next_slot", 0.0)
    monkeypatch.setattr(gdelt, "MIN_INTERVAL_S", 0.0)
    monkeypatch.setattr(gdelt.Gdelt, "_next_slot", 0.0)
    monkeypatch.setattr(sec_edgar, "MIN_INTERVAL_S", 0.0)
    forexfactory.ForexFactory.reset_process_state()
    return r


def _ecb():
    files = {"FM": "ecb_key_rates.csv", "EST": "ecb_estr.csv", "YC": "ecb_yield_curve.csv",
             "IRS": "ecb_long_rates.csv", "HICP": "ecb_hicp.csv"}
    return Recorder({f"{ecb.BASE_URL}/{flow}/": (200, fixture_text(name)) for flow, name in files.items()})


async def test_macro_snapshots_are_kept_once(rt):
    redis = MemRedis()
    rec = Recorder({fred.OBSERVATIONS_URL: (200, fixture_text("fred_observations_DGS10.json"))})
    src = fred.Fred({"api_key": KEY}, rec.client(), redis)
    await src.snapshot()
    rows = rt.rows("macro")
    assert {r["source"] for r in rows} == {"fred"} and len(rows) == 2 * len(fred.SERIES)
    await src.snapshot()  # cached: the same values, nothing new
    assert len(rt.rows("macro")) == 2 * len(fred.SERIES)
    await ecb.Ecb({}, _ecb().client(), redis).snapshot()
    spread = [r for r in rt.rows("macro") if r["series"] == "IT_DE_10Y"]
    assert [str(r["value"]) for r in spread] == ["1.264", "0.889"] and spread[0]["period"] == "2026-10"


async def test_macro_history_for_the_backfill(rt):
    rec = _ecb()
    out = await ecb.Ecb({}, rec.client()).history("IRS", "2000-01-01")
    assert {"IT_10Y", "DE_10Y", "IT_DE_10Y", "ES_DE_10Y"} <= set(out)
    assert "startPeriod=2000-01-01" in str(rec.requests[0].url)
    rows = await dati_jobs.backfill_rows(ecb.Ecb({}, _ecb().client()), "ecb", "IRS")
    assert {r["series"] for r in rows} >= {"IT_DE_10Y"} and all(r["source"] == "ecb" for r in rows)
    rec = Recorder({fred.OBSERVATIONS_URL: (200, fixture_text("fred_observations_DGS10.json"))})
    rows = await dati_jobs.backfill_rows(fred.Fred({"api_key": KEY}, rec.client()), "fred", "CPIAUCSL")
    params = rec.requests[0].url.params
    assert params["observation_start"] == "2000-01-01" and params["sort_order"] == "asc" and params["units"] == "pc1"
    assert rows and all(r["series"] == "CPIAUCSL" for r in rows)
    rec = Recorder({f"{eurostat.BASE_URL}/prc_hicp_minr": (200, fixture_json("eurostat_hicp.json"))})
    rows = await dati_jobs.backfill_rows(eurostat.Eurostat({}, rec.client()), "eurostat", "HICP")
    assert "sinceTimePeriod=2000-01" in str(rec.requests[0].url)
    assert {r["series"] for r in rows} <= {"HICP_DE", "HICP_IT", "HICP_FR", "HICP_EA"} and rows


async def test_sentiment_predictions_events_and_news_are_kept(rt):
    redis = MemRedis()
    await feargreed.FearGreed({}, Recorder({feargreed.URL: (200, fixture_json("feargreed_fng.json"))}).client(),
                              redis).index(5)
    await cboe.Cboe({}, Recorder({cboe.URL: (200, fixture_text("cboe_VIX_History.csv"))}).client(), redis).vix(5)
    await cftc.Cftc({}, Recorder({cftc.URL: (200, fixture_json("cftc_cot_legacy.json"))}).client(),
                    redis).positions()
    series = {r["series"] for r in rt.rows("sentimento")}
    assert {"fear_greed", "VIX", "cftc:EUR"} <= series
    await polymarket.Polymarket({}, Recorder({polymarket.EVENTS_URL: (
        200, fixture_json("polymarket_events_fed-rates.json"))}).client(), redis).markets("fed", 5)
    assert rt.rows("previsioni") and all(r["topic"] == "fed" for r in rt.rows("previsioni"))
    await forexfactory.ForexFactory({}, Recorder({forexfactory.URL: (
        200, fixture_json("ff_calendar_thisweek.json"))}).client(), redis).week()
    assert any(r["kind"] == "macro" and r["source"] == "forexfactory" for r in rt.rows("eventi"))
    sec = Recorder({sec_edgar.TICKERS_URL: (200, fixture_json("sec_company_tickers.json")),
                    "https://data.sec.gov/submissions/": (200, fixture_json("sec_submissions_AAPL.json")),
                    "https://data.sec.gov/api/xbrl/companyfacts/": (200, fixture_json("sec_companyfacts_AAPL.json"))})
    await sec_edgar.SecEdgar({}, sec.client(), redis).company("AAPL", ("8-K",), 3)
    filings = [r for r in rt.rows("eventi") if r["kind"] == "filing"]
    assert filings and all(r["symbol"] == "AAPL" and r["link"] for r in filings)
    g = Recorder({gdelt.URL: lambda req: __import__("httpx").Response(200, json=fixture_json(
        "gdelt_timelinetone.json" if req.url.params.get("mode") == "timelinetone" else "gdelt_artlist.json"))})
    await gdelt.Gdelt({}, g.client(), None).search("Federal Reserve", 3, 10)
    assert rt.rows("notizie") and all(r["provider"] == "gdelt" for r in rt.rows("notizie"))
    assert any(r["source"] == "gdelt" and r["series"] == "tono:Federal Reserve" for r in rt.rows("sentimento"))
