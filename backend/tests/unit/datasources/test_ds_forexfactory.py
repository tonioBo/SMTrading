"""ForexFactory's weekly calendar: parsing the public JSON file, at most one read an hour
(shared through Redis, and per process), the last copy kept, filters of the tool."""

from datetime import UTC, date, datetime, timedelta

import pytest
from ds_fakes import BrokenRedis, MemRedis, Recorder, fixture_json, fixture_text

from smtrading.datasources import forexfactory as ff
from smtrading.datasources.base import DATA_SOURCES, SourceError

URL = ff.URL
NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)  # Tuesday


@pytest.fixture(autouse=True)
def _fresh_process():
    ff.ForexFactory.reset_process_state()
    yield
    ff.ForexFactory.reset_process_state()


def test_registered():
    assert DATA_SOURCES["forexfactory"] is ff.ForexFactory
    assert ff.ForexFactory.default_rate_limit_per_min == 1


def test_parse_real_shape():
    events = ff.parse_week(fixture_json("ff_calendar_thisweek.json"))
    first = events[0]
    assert first == {"title": "OPEC-JMMC Meetings", "currency": "All",
                     "time_utc": "2026-11-29T10:15:00Z", "importance": "medium",
                     "forecast": None, "previous": None}
    jp = next(e for e in events if e["currency"] == "JPY" and e["forecast"])
    assert jp["forecast"] == "2.0%" and jp["previous"] == "2.2%"
    assert {e["importance"] for e in events} <= {"low", "medium", "high", "holiday", "none"}
    assert events == sorted(events, key=lambda e: e["time_utc"])


def test_parse_skips_broken_rows():
    raw = [{"title": "ok", "country": "USD", "date": "2026-12-04T08:30:00-05:00",
            "impact": "High", "forecast": "50K", "previous": "40K"},
           {"title": "no date", "country": "USD", "impact": "High"},
           {"title": "bad date", "country": "USD", "date": "domani", "impact": "High"},
           "not a dict"]
    events = ff.parse_week(raw)
    assert [e["title"] for e in events] == ["ok"]
    assert events[0]["time_utc"] == "2026-12-04T13:30:00Z"
    with pytest.raises(SourceError):
        ff.parse_week({"not": "a list"})


async def _source(rec: Recorder, redis=None):
    return ff.ForexFactory({}, rec.client(), redis)


async def test_reads_at_most_once_an_hour_across_processes():
    redis = MemRedis()
    rec = Recorder({URL: (200, fixture_text("ff_calendar_thisweek.json"))})
    src = await _source(rec, redis)
    week = await src.week(now=NOW)
    assert len(rec.requests) == 1 and week["events"] and week["stale"] is False
    assert rec.requests[0].headers["user-agent"] == ff.USER_AGENT
    # same process, 10 minutes later: the copy
    await src.week(now=NOW + timedelta(minutes=10))
    # «another process» (process state reset), cache still fresh: the copy
    ff.ForexFactory.reset_process_state()
    await (await _source(rec, redis)).week(now=NOW + timedelta(minutes=50))
    assert len(rec.requests) == 1
    # after the hour the file is read again
    ff.ForexFactory.reset_process_state()
    redis.data.pop(ff.GATE_KEY)  # the gate expired (TTL one hour)
    await (await _source(rec, redis)).week(now=NOW + timedelta(minutes=61))
    assert len(rec.requests) == 2
    assert redis.ttl[ff.GATE_KEY] == 3600


async def test_failed_read_waits_the_hour_and_keeps_the_last_copy():
    redis = MemRedis()
    good = Recorder({URL: (200, fixture_text("ff_calendar_thisweek.json"))})
    await (await _source(good, redis)).week(now=NOW)
    ff.ForexFactory.reset_process_state()
    redis.data.pop(ff.GATE_KEY)
    bad = Recorder({URL: (503, "down")})
    src = await _source(bad, redis)
    week = await src.week(now=NOW + timedelta(hours=2))  # read fails: the last copy, stale
    assert len(bad.requests) == 1 and week["stale"] is True and week["events"]
    assert src.outcome == (False, "HTTP 503")
    await src.week(now=NOW + timedelta(hours=2, minutes=5))  # no new attempt within the hour
    assert len(bad.requests) == 1


async def test_nothing_read_yet_is_unavailable():
    rec = Recorder({URL: (500, "boom")})
    src = await _source(rec, MemRedis())
    with pytest.raises(SourceError) as e:
        await src.week(now=NOW)
    assert "non disponibile" in str(e.value) or "errore" in str(e.value)
    with pytest.raises(SourceError) as e:  # within the hour: no new request
        await src.week(now=NOW + timedelta(minutes=5))
    assert len(rec.requests) == 1
    assert "una volta l'ora" in str(e.value)


async def test_redis_down_keeps_the_process_limit_and_memory():
    rec = Recorder({URL: (200, fixture_text("ff_calendar_thisweek.json"))})
    src = await _source(rec, BrokenRedis())
    await src.week(now=NOW)
    week = await src.week(now=NOW + timedelta(minutes=30))
    assert len(rec.requests) == 1 and week["events"]


def test_current_week_is_sunday_to_saturday_new_york():
    assert ff.current_week(NOW) == (date(2026, 11, 29), date(2026, 12, 5))
    sunday_eve = datetime(2026, 11, 29, 23, 0, tzinfo=UTC)  # Sunday 18:00 New York
    assert ff.current_week(sunday_eve) == (date(2026, 11, 29), date(2026, 12, 5))


def test_filter_events():
    events = ff.parse_week(fixture_json("ff_calendar_thisweek.json"))
    high_usd = ff.filter_events(events, currencies={"USD"}, min_importance="high")
    assert high_usd and all(e["currency"] == "USD" and e["importance"] == "high" for e in high_usd)
    medium = ff.filter_events(events, min_importance="medium")
    assert {e["importance"] for e in medium} <= {"medium", "high"}
    assert all("time_rome" in e for e in medium)
    day = date(2026, 12, 1)
    only_day = ff.filter_events(events, start=day, end=day)
    assert only_day and all(e["time_rome"].startswith("2026-12-01") for e in only_day)
    # holidays and «none» only when every importance is asked
    assert all(e["importance"] in ("low", "medium", "high", "holiday", "none")
               for e in ff.filter_events(events, min_importance="low"))
