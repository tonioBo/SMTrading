"""«Gemelli senza agenti»: when a market's day is evaluated (after the close, trading days
only: holidays, early closes and the admin's manual closures applied) and the order keys."""

from datetime import UTC, date, datetime, time

import pytest

from smtrading.instruments.market_hours import Closure, set_closures
from smtrading.twins.calendar import bar_day, due_day
from smtrading.twins.core import coid, coid_ref, same_ref, twin_name


@pytest.fixture(autouse=True)
def _no_closures():
    set_closures([])
    yield
    set_closures([])


def at(d: int, h: int, m: int = 0) -> datetime:
    return datetime(2026, 11, d, h, m, tzinfo=UTC)


def test_us_day_is_due_half_an_hour_after_the_close():
    # Wednesday 25/11: NYSE closes 21:00 UTC (16:00 New York, 22:00 Rome)
    assert due_day("NYSE", at(25, 21, 29)) is None
    assert due_day("NYSE", at(25, 21, 30)) == (date(2026, 11, 25), at(25, 21))
    assert due_day("NASDAQ", at(25, 23)) == (date(2026, 11, 25), at(25, 21))


def test_holiday_has_no_day_and_the_last_session_waits_for_the_next_open():
    # Thursday 26/11 Thanksgiving: still Wednesday's day (done once), never Thursday's
    assert due_day("NYSE", at(26, 22)) == (date(2026, 11, 25), at(25, 21))
    # Friday 27/11 half day: closes 18:00 UTC, due at 18:30 UTC
    assert due_day("NYSE", at(27, 15)) is None  # Friday's session is open: nothing late
    assert due_day("NYSE", at(27, 18, 29)) is None
    assert due_day("NYSE", at(27, 18, 30)) == (date(2026, 11, 27), at(27, 18))
    # the weekend: Friday until Monday's open
    assert due_day("NYSE", at(29, 12)) == (date(2026, 11, 27), at(27, 18))
    assert due_day("NYSE", at(30, 14, 31)) is None  # Monday open: Friday is over


def test_eu_day_is_due_at_six_in_rome():
    assert due_day("MTA", at(23, 16, 59)) is None
    assert due_day("MTA", at(23, 17)) == (date(2026, 11, 23), at(23, 16, 30))
    assert due_day("XETRA", at(26, 17)) == (date(2026, 11, 26), at(26, 16, 30))  # open


def test_manual_closure_skips_the_day():
    set_closures([Closure("MTA", date(2026, 11, 24), "closed", None)])
    assert due_day("MTA", at(24, 18)) == (date(2026, 11, 23), at(23, 16, 30))
    set_closures([Closure("MTA", date(2026, 11, 24), "early_close", time(12, 0))])
    assert due_day("MTA", at(24, 11, 30)) == (date(2026, 11, 24), at(24, 11))


def test_crypto_and_fx_days():
    assert due_day("CRYPTO", at(24, 0, 29)) == (date(2026, 11, 22), at(23, 0))
    assert due_day("CRYPTO", at(24, 0, 30)) == (date(2026, 11, 23), at(24, 0))
    assert due_day("FX", at(28, 1)) == (date(2026, 11, 27), at(28, 0))
    assert due_day("FX", at(29, 1)) is None and due_day("FX", at(30, 1)) is None
    assert due_day("LSE_UNKNOWN", at(24, 12)) is None


def test_bar_day():
    assert bar_day("NYSE", at(25, 0)) == date(2026, 11, 25)  # 00:00 UTC stamp
    assert bar_day("NYSE", at(25, 5)) == date(2026, 11, 25)  # New York midnight
    assert bar_day("MTA", datetime(2026, 11, 24, 23, 0, tzinfo=UTC)) == date(2026, 11, 25)
    assert bar_day("CRYPTO", at(25, 0)) == date(2026, 11, 25)


def test_order_keys_and_names():
    key = coid(date(2026, 11, 25), "buy", "AAPL", "STR-001")
    assert key == "gemello:20261125:buy:AAPL:STR-001"
    assert coid_ref(key) == "STR-001" and coid_ref("smt-auto-1") is None
    assert coid_ref(None) is None
    long_ref = "R" * 200
    cut = coid(date(2026, 11, 25), "buy", "AAPL", long_ref)
    assert len(cut) == 128 and same_ref(coid_ref(cut), long_ref, cut)
    assert not same_ref(coid_ref(key), "STR-002", key)
    assert twin_name("Portafoglio Alpaca") == "Gemello · Portafoglio Alpaca"
    assert len(twin_name("x" * 300)) == 128
