"""SEC EDGAR: ticker → CIK, the recent filings and the key financial facts, parsed from
trimmed copies of the real answers; a generic project User-Agent, at most 10 requests a
second, caches."""

import time

import pytest
from ds_fakes import MemRedis, Recorder, fixture_json, fixture_text

from smtrading.datasources import sec_edgar as sec
from smtrading.datasources.base import DATA_SOURCES, SourceError

CIK = 320193
SUB = f"https://data.sec.gov/submissions/CIK{CIK:010d}.json"
FACTS = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{CIK:010d}.json"


@pytest.fixture(autouse=True)
def _no_pacing(monkeypatch):
    sec.SecEdgar.reset_process_state()
    yield
    sec.SecEdgar.reset_process_state()


def _routes(**over):
    routes = {sec.TICKERS_URL: (200, fixture_text("sec_company_tickers.json")),
              SUB: (200, fixture_text("sec_submissions_AAPL.json")),
              FACTS: (200, fixture_text("sec_companyfacts_AAPL.json"))}
    routes.update(over)
    return Recorder(routes)


def test_registered_and_polite():
    assert DATA_SOURCES["sec_edgar"] is sec.SecEdgar
    assert sec.MIN_INTERVAL_S >= 0.1  # at most 10 requests a second
    assert sec.USER_AGENT == "SMTrading research bot (contact via project)"
    assert "@" not in sec.USER_AGENT


def test_sec_symbol():
    assert sec.sec_symbol("aapl") == "AAPL"
    assert sec.sec_symbol("BRK.B") == "BRK-B"
    assert sec.sec_symbol(" brk-b ") == "BRK-B"
    for bad in ("ENI.MI", "BTC-USD", "EURUSD=X", "SAP.DE", ""):
        assert sec.sec_symbol(bad) is None, bad


def test_parse_tickers():
    m = sec.parse_tickers(fixture_json("sec_company_tickers.json"))
    assert m["AAPL"] == [320193, "Apple Inc."]
    assert m["BRK-B"][0] == 1067983


def test_parse_filings_real_shape():
    rows = sec.parse_filings(fixture_json("sec_submissions_AAPL.json"))
    assert rows[0]["form"] == "4" and rows[0]["filed"] == "2026-11-30"
    assert rows[0]["link"] == ("https://www.sec.gov/Archives/edgar/data/320193/"
                               "000114036126046128/xslF345X06/form4.xml")
    earnings = next(r for r in rows if r["form"] == "8-K" and "2.02" in r["items"])
    assert earnings["filed"] == "2026-11-02"
    assert "Results of Operations and Financial Condition" in earnings["title"]
    assert earnings["items"] == ["2.02", "9.01"]
    annual = next(r for r in rows if r["form"] == "10-K")
    assert annual["title"] == "Annual report" and annual["report_date"] == "2026-09-26"
    assert annual["link"].endswith("/aapl-20260926.htm")
    picked = sec.pick_filings(rows, sec.DEFAULT_FORMS, 20)
    assert {r["form"] for r in picked} <= {"4", "8-K", "10-Q", "10-K"}
    assert [r["form"] for r in sec.pick_filings(rows, ("10-Q",), 1)] == ["10-Q"]
    assert any(r["form"] == "SC 13G/A" for r in sec.pick_filings(rows, ("SC 13G",), 5))


def test_parse_facts_latest_quarter_year_and_balance():
    facts = sec.parse_facts(fixture_json("sec_companyfacts_AAPL.json"))
    rev = facts["revenue"]
    assert rev["year"]["value"] == "478834000000" and rev["year"]["end"] == "2026-09-26"
    assert rev["year"]["form"] == "10-K" and rev["year"]["unit"] == "USD"
    assert rev["quarter"]["value"] == "109417000000" and rev["quarter"]["start"] == "2026-03-29"
    assert facts["eps_diluted"]["year"]["value"] == "8.98"
    assert facts["eps_diluted"]["year"]["unit"] == "USD/shares"
    assert facts["total_assets"]["value"] == "404548000000"
    assert facts["total_assets"]["end"] == "2026-09-26"
    assert facts["shares_outstanding"]["value"] == "14532182000"
    assert facts["long_term_debt"]["value"] == "68208000000"  # non-current first
    assert set(facts) == set(sec.FLOW_FACTS) | set(sec.STOCK_FACTS) | {"shares_outstanding"}


def test_parse_facts_without_us_gaap():
    assert sec.parse_facts({"cik": 1, "facts": {"ifrs-full": {}}}) is None


async def test_company_filings_and_caches():
    rec = _routes()
    redis = MemRedis()
    src = sec.SecEdgar({}, rec.client(), redis)
    out = await src.company("AAPL", sec.DEFAULT_FORMS, 5)
    assert out["cik"] == CIK and out["name"] == "Apple Inc."
    assert len(out["filings"]) == 5 and out["facts"]["revenue"]["year"]["value"]
    assert all(r.headers["user-agent"] == sec.USER_AGENT for r in rec.requests)
    n = len(rec.requests)
    assert n == 3
    await src.company("AAPL", ("10-K",), 5)  # everything from the cache
    assert len(rec.requests) == n
    assert redis.ttl[sec.TICKERS_KEY] == sec.TICKERS_TTL_S


async def test_unknown_symbol_and_no_facts():
    rec = _routes(**{FACTS: (404, "nope")})
    src = sec.SecEdgar({}, rec.client(), MemRedis())
    with pytest.raises(LookupError):
        await src.company("ZZZZ", sec.DEFAULT_FORMS, 5)
    with pytest.raises(LookupError):
        await src.company("ENI.MI", sec.DEFAULT_FORMS, 5)
    out = await src.company("AAPL", sec.DEFAULT_FORMS, 5)
    assert out["facts"] is None and out["filings"]
    assert src.outcome == (True, None)  # a company without structured data is not a failure


async def test_edgar_down():
    rec = _routes(**{SUB: (503, "busy")})
    src = sec.SecEdgar({}, rec.client(), MemRedis())
    with pytest.raises(SourceError) as e:
        await src.company("AAPL", sec.DEFAULT_FORMS, 5)
    assert "SEC EDGAR" in str(e.value) and "503" in str(e.value)
    assert src.outcome == (False, "HTTP 503")


async def test_pacing_at_most_ten_a_second():
    rec = _routes()
    src = sec.SecEdgar({}, rec.client(), None)
    started = time.monotonic()
    for _ in range(4):
        await src._json(SUB)
    assert time.monotonic() - started >= 3 * sec.MIN_INTERVAL_S * 0.95
