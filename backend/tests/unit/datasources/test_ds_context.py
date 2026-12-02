"""Phase 3 context sources (spec 2026-12-01): Eurostat (inflation, GDP, unemployment for
DE/IT/FR and the euro area, JSON-stat answers) and GDELT DOC 2.0 (world news with tone, one
request every 5 seconds at most, cached)."""

import time

import httpx
import pytest
from ds_fakes import MemRedis, Recorder, fixture_json, fixture_text

from smtrading.datasources import eurostat, gdelt
from smtrading.datasources.base import DATA_SOURCES, SourceError

# ---- Eurostat --------------------------------------------------------------------------


def test_registered():
    assert DATA_SOURCES["eurostat"] is eurostat.Eurostat
    assert DATA_SOURCES["gdelt"] is gdelt.Gdelt


def test_parse_jsonstat():
    rows = eurostat.parse_jsonstat(fixture_json("eurostat_unemployment.json"))
    assert set(rows) == {"EA21", "DE", "FR", "IT"}
    # the newest period first, missing values skipped (2026-10 is not out for DE/FR/IT)
    assert [(p, str(v)) for p, v in rows["IT"]] == [("2026-09", "6.3"), ("2026-08", "6.2"),
                                                     ("2026-07", "6.1")]
    assert rows["EA21"][0][0] == "2026-09"
    with pytest.raises(ValueError):
        eurostat.parse_jsonstat({"error": [{"status": 404}]})


def _eurostat_routes(**over):
    files = {"prc_hicp_minr": "eurostat_hicp.json", "namq_10_gdp": "eurostat_gdp.json",
             "une_rt_m": "eurostat_unemployment.json"}
    routes = {f"{eurostat.BASE_URL}/{ds}": over.get(ds, (200, fixture_text(name)))
              for ds, name in files.items()}
    return Recorder(routes)


async def test_eurostat_snapshot():
    rec = _eurostat_routes()
    src = eurostat.Eurostat({}, rec.client(), MemRedis())
    out = await src.snapshot()
    ids = [s["id"] for s in out]
    assert ids == [f"{i.id}_{c}" for i in eurostat.INDICATORS for c, _ in eurostat.COUNTRIES]
    by = {s["id"]: s for s in out}
    assert by["HICP_IT"]["value"] == "5.6" and by["HICP_IT"]["date"] == "2026-11"
    assert by["HICP_EA"]["value"] == "3.7" and by["HICP_EA"]["previous"] == "4.0"
    assert by["GDP_QOQ_DE"]["date"] == "2026-Q3" and by["GDP_QOQ_DE"]["value"] == "0.1"
    assert by["UNEMP_EA"]["value"] == "6.5"  # the euro area as EA21 in this dataset
    assert by["UNEMP_IT"]["value"] == "6.3" and by["UNEMP_IT"]["change"] == "0.1"
    assert "Italia" in by["HICP_IT"]["name"]
    first = rec.requests[0].url.params
    assert first.get_list("geo") == ["DE", "IT", "FR", *eurostat.EA_CODES]
    assert first["lastTimePeriod"] == "4" and first["format"] == "JSON"
    assert len(rec.requests) == len(eurostat.INDICATORS)
    await src.snapshot()
    assert len(rec.requests) == len(eurostat.INDICATORS)  # cached
    assert "Eurostat" in eurostat.ATTRIBUTION


async def test_eurostat_partial_and_total_failure():
    rec = _eurostat_routes(une_rt_m=(503, "busy"))
    out = await eurostat.Eurostat({}, rec.client(), None).snapshot()
    by = {s["id"]: s for s in out}
    assert by["UNEMP_IT"]["value"] is None and by["UNEMP_IT"]["error"] == "non disponibile"
    assert by["HICP_DE"]["value"] == "2.7"
    down = Recorder({eurostat.BASE_URL: (503, "busy")})
    with pytest.raises(SourceError) as e:
        await eurostat.Eurostat({}, down.client(), None).snapshot()
    assert "Eurostat" in str(e.value)


# ---- GDELT -----------------------------------------------------------------------------

@pytest.fixture
def fast(monkeypatch):
    monkeypatch.setattr(gdelt, "MIN_INTERVAL_S", 0.05)
    gdelt.Gdelt.reset_process_state()
    yield
    gdelt.Gdelt.reset_process_state()


def _gdelt_routes(tone=None):
    def answer(request: httpx.Request):
        mode = request.url.params["mode"]
        if mode == "artlist":
            return httpx.Response(200, text=fixture_text("gdelt_artlist.json"))
        if tone is not None:
            return tone
        return httpx.Response(200, text=fixture_text("gdelt_timelinetone.json"))

    return Recorder({gdelt.URL: answer})


async def test_gdelt_search(fast):
    rec = _gdelt_routes()
    redis = MemRedis()
    src = gdelt.Gdelt({}, rec.client(), redis)
    out = await src.search("Apple", days=3, limit=2, language="english")
    assert [a["domain"] for a in out["articles"]] == ["fool.com", "idahostatejournal.com"]
    a = out["articles"][0]
    assert a["seen_at"] == "2026-12-01T11:30:00Z" and a["country"] == "United States"
    assert a["url"].startswith("https://www.fool.com/") and a["title"]
    tone = out["tone"]
    assert tone["points"] == 12 and tone["latest_at"] == "2026-12-01T11:30:00Z"
    assert tone["latest"] == "1.91" and tone["average"] is not None
    modes = [r.url.params["mode"] for r in rec.requests]
    assert modes == ["artlist", "timelinetone"]
    q = rec.requests[0].url.params
    assert q["query"] == "Apple sourcelang:english" and q["timespan"] == "3d"
    assert q["maxrecords"] == "2" and q["format"] == "json" and q["sort"] == "datedesc"
    await src.search("Apple", days=3, limit=2, language="english")
    assert len(rec.requests) == 2  # cached
    assert "GDELT" in gdelt.ATTRIBUTION


async def test_gdelt_paces_requests(fast):
    rec = _gdelt_routes()
    src = gdelt.Gdelt({}, rec.client(), MemRedis())
    t0 = time.monotonic()
    await src.search("Fed rates", days=1, limit=3)
    assert time.monotonic() - t0 >= gdelt.MIN_INTERVAL_S  # two requests, spaced


async def test_gdelt_no_articles_asks_no_tone(fast):
    rec = Recorder({gdelt.URL: (200, {})})
    out = await gdelt.Gdelt({}, rec.client(), None).search("zzqxqv", days=3, limit=5)
    assert out == {"articles": [], "tone": None}
    assert len(rec.requests) == 1


async def test_gdelt_tone_rate_limited_keeps_the_articles(fast):
    rec = _gdelt_routes(tone=httpx.Response(429, text="Please limit requests"))
    src = gdelt.Gdelt({}, rec.client(), None)
    out = await src.search("Apple", days=3, limit=5)
    assert len(out["articles"]) == 3 and out["tone"] is None
    assert "troppe richieste" in out["tone_error"] and src.outcome == (True, None)


async def test_gdelt_refused_and_rate_limited(fast):
    refused = Recorder({gdelt.URL: (200, "The specified phrase is too short.")})
    with pytest.raises(SourceError) as e:
        await gdelt.Gdelt({}, refused.client(), None).search("ab", days=3, limit=5)
    assert "rifiutato" in str(e.value)
    busy = Recorder({gdelt.URL: (429, "Please limit requests to one every 5 seconds or contact x@y")})
    with pytest.raises(SourceError) as e:
        await gdelt.Gdelt({}, busy.client(), None).search("Apple", days=3, limit=5)
    assert "troppe richieste" in str(e.value) and "@" not in str(e.value)
