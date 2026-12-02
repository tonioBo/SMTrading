from datetime import UTC, date, datetime, time, timedelta

import pytest

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.instruments.market_hours import (
    MARKETS,
    STATUS_MARKETS,
    Closure,
    all_market_status,
    market_status,
    previous_session_open,
    set_closures,
)


@pytest.fixture(autouse=True)
def _no_closures():
    set_closures([])
    yield
    set_closures([])


def utc(*args) -> datetime:
    return datetime(*args, tzinfo=UTC)


def test_xnas_open_midweek():
    s = market_status("NASDAQ", utc(2026, 11, 11, 15, 0))
    assert s.is_open
    assert s.next_close == utc(2026, 11, 11, 21, 0)


def test_xnas_saturday_closed_next_open_monday():
    s = market_status("NASDAQ", utc(2026, 11, 14, 12, 0))
    assert not s.is_open
    assert s.next_open == utc(2026, 11, 16, 14, 30)


def test_xnas_thanksgiving_closed():
    assert not market_status("NYSE", utc(2026, 11, 26, 16, 0)).is_open


def test_xmil_christmas_closed():
    assert not market_status("MTA", utc(2026, 12, 25, 10, 0)).is_open


def test_xetra_open():
    assert market_status("XETRA", utc(2026, 11, 11, 10, 0)).is_open


def test_fx_saturday_closed_sunday_evening_open():
    closed = market_status("FX", utc(2026, 11, 14, 12, 0))
    assert not closed.is_open
    assert closed.next_open == utc(2026, 11, 15, 22, 0)
    assert market_status("FX", utc(2026, 11, 15, 23, 0)).is_open
    assert not market_status("FX", utc(2026, 11, 13, 22, 0)).is_open
    assert market_status("FX", utc(2026, 11, 13, 21, 59)).is_open
    assert market_status("FX", utc(2026, 11, 11, 12, 0)).next_close == utc(2026, 11, 13, 22, 0)


def test_crypto_always_open():
    s = market_status("CRYPTO", utc(2026, 11, 14, 3, 0))
    assert s.is_open and s.next_open is None and s.next_close is None


def test_unknown_market():
    with pytest.raises(SMTError) as e:
        market_status("FOO", utc(2026, 11, 11, 15, 0))
    assert e.value.code == ErrorCode.NOT_FOUND


def test_naive_datetime_rejected():
    with pytest.raises(ValueError):
        market_status("FX", datetime(2026, 11, 11, 12, 0))


def test_all_market_status():
    names = {s.market for s in all_market_status(utc(2026, 11, 11, 15, 0))}
    assert names == {"NASDAQ", "NYSE", "MTA", "XETRA", "EURONEXT_PARIS", "EURONEXT_AMSTERDAM",
                     "EURONEXT_BRUSSELS", "EURONEXT_LISBON", "EURONEXT_DUBLIN", "MADRID", "SIX",
                     "STOCKHOLM", "COPENHAGEN", "HELSINKI", "OSLO", "VIENNA", "CRYPTO", "FX", "LSE"}


def test_new_european_markets_hours():
    """The markets of the 2026-12 enlargement: their own calendars (local holidays, Oslo's earlier close)."""
    for market in ("EURONEXT_AMSTERDAM", "MADRID", "SIX", "STOCKHOLM", "HELSINKI", "VIENNA"):
        s = market_status(market, utc(2026, 11, 11, 10, 0))
        assert s.is_open and s.next_close == utc(2026, 11, 11, 16, 30), market
    assert market_status("OSLO", utc(2026, 11, 11, 10, 0)).next_close == utc(2026, 11, 11, 15, 20)
    assert not market_status("SIX", utc(2026, 12, 25, 10, 0)).is_open
    assert not market_status("STOCKHOLM", utc(2026, 12, 24, 10, 0)).is_open  # Christmas Eve


def test_euronext_paris_hours():
    s = market_status("EURONEXT_PARIS", utc(2026, 11, 11, 10, 0))
    assert s.is_open and s.next_close == utc(2026, 11, 11, 16, 30)
    closed = market_status("EURONEXT_PARIS", utc(2026, 11, 11, 17, 0))
    assert not closed.is_open and closed.next_open == utc(2026, 11, 12, 8, 0)
    assert not market_status("EURONEXT_PARIS", utc(2026, 12, 25, 10, 0)).is_open


def test_lse_hours_and_boxing_day():
    assert market_status("LSE", utc(2026, 11, 16, 9, 0)).is_open
    assert not market_status("LSE", utc(2026, 12, 28, 10, 0)).is_open  # Boxing Day (observed)


def test_lse_not_tradable_market():
    assert "LSE" not in MARKETS
    assert "LSE" in STATUS_MARKETS


def test_manual_closed_day():
    set_closures([Closure("NYSE", date(2026, 11, 18), "closed", None)])
    s = market_status("NYSE", utc(2026, 11, 18, 15, 0))
    assert not s.is_open
    assert s.next_open == utc(2026, 11, 19, 14, 30)
    before = market_status("NYSE", utc(2026, 11, 17, 22, 0))  # the evening before
    assert not before.is_open and before.next_open == utc(2026, 11, 19, 14, 30)
    assert market_status("NASDAQ", utc(2026, 11, 18, 15, 0)).is_open  # another market


def test_manual_early_close():
    set_closures([Closure("NYSE", date(2026, 11, 18), "early_close", time(12))])  # ET
    s = market_status("NYSE", utc(2026, 11, 18, 16, 30))
    assert s.is_open and s.next_close == utc(2026, 11, 18, 17, 0)
    after = market_status("NYSE", utc(2026, 11, 18, 17, 1))
    assert not after.is_open and after.next_open == utc(2026, 11, 19, 14, 30)
    before = market_status("NYSE", utc(2026, 11, 18, 12, 0))  # before the open
    assert not before.is_open and before.next_open == utc(2026, 11, 18, 14, 30)
    assert before.next_close == utc(2026, 11, 18, 17, 0)


def test_closure_never_opens_a_holiday():
    set_closures([Closure("NYSE", date(2026, 11, 26), "early_close", time(13))])  # Thanksgiving
    assert not market_status("NYSE", utc(2026, 11, 26, 16, 0)).is_open


def test_previous_session_open():
    assert previous_session_open("NYSE", utc(2026, 11, 16, 15, 0)) == utc(2026, 11, 13, 14, 30)
    assert previous_session_open("NYSE", utc(2026, 11, 14, 12, 0)) == utc(2026, 11, 12, 14, 30)
    assert previous_session_open("NYSE", utc(2026, 11, 27, 15, 0)) == utc(2026, 11, 25, 14, 30)
    set_closures([Closure("NYSE", date(2026, 11, 25), "closed", None)])
    assert previous_session_open("NYSE", utc(2026, 11, 27, 15, 0)) == utc(2026, 11, 24, 14, 30)
    at = utc(2026, 11, 14, 12, 0)
    assert previous_session_open("CRYPTO", at) == at - timedelta(hours=24)


def test_previous_session_open_fx():
    at = utc(2026, 11, 11, 12, 0)
    assert previous_session_open("FX", at) == at - timedelta(hours=24)
    # closed on Saturday: the weekly close (Friday 22:00) minus 24 h
    assert previous_session_open("FX", utc(2026, 11, 14, 12, 0)) == utc(2026, 11, 12, 22, 0)


def test_session_on_is_memoised_until_the_closures_change(monkeypatch):
    import smtrading.instruments.market_hours as mh

    day = date(2026, 11, 18)
    first = mh.session_on("NYSE", day)
    calls = []
    real = mh._calendar
    monkeypatch.setattr(mh, "_calendar", lambda code: calls.append(code) or real(code))
    assert mh.session_on("NYSE", day) == first
    assert calls == []  # served from the memo
    set_closures([Closure("NYSE", day, "early_close", time(12))])
    assert mh.session_on("NYSE", day)[1] == utc(2026, 11, 18, 17, 0)  # recomputed
    assert calls
