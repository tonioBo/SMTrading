"""«Gemelli senza agenti», the evening recap on Telegram: when it is due (pure, exchange
calendars): after the US close + 40 minutes (after the twins' US evaluation at close +
30), on a US half day after its early close, on a day only Europe trades after the
European close + 40 minutes, never on a weekend or a day with no session."""

from datetime import UTC, date, datetime

import pytest

from smtrading.instruments.market_hours import set_closures
from smtrading.twins.recap import due_at, previous_recap


@pytest.fixture(autouse=True)
def _no_closures():
    set_closures([])
    yield
    set_closures([])


def test_after_the_us_close():
    # Monday 30/11/2026: NYSE closes 16:00 New York = 21:00 UTC (22:00 Rome)
    assert due_at(date(2026, 11, 30)) == datetime(2026, 11, 30, 21, 40, tzinfo=UTC)


def test_us_half_day_after_the_early_close():
    # Friday 27/11/2026, the day after Thanksgiving: NYSE closes at 13:00 New York
    assert due_at(date(2026, 11, 27)) == datetime(2026, 11, 27, 18, 40, tzinfo=UTC)


def test_only_europe_trades_after_the_european_close():
    # Thanksgiving 26/11/2026: NYSE closed, XETRA / MTA / Paris close 17:30 Rome
    assert due_at(date(2026, 11, 26)) == datetime(2026, 11, 26, 17, 10, tzinfo=UTC)


def test_weekend_and_no_session_days_have_no_recap():
    assert due_at(date(2026, 11, 28)) is None
    assert due_at(date(2026, 11, 29)) is None
    assert due_at(date(2026, 12, 25)) is None  # Christmas: every exchange closed


def test_previous_recap_skips_the_weekend():
    assert previous_recap(date(2026, 11, 30)) == (
        date(2026, 11, 27), datetime(2026, 11, 27, 18, 40, tzinfo=UTC))
    assert previous_recap(date(2026, 12, 1)) == (
        date(2026, 11, 30), datetime(2026, 11, 30, 21, 40, tzinfo=UTC))
