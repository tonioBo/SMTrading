"""Lab runs: the period of a development run never reaches the hidden last year; the
one-time final run covers exactly that year."""

from datetime import date

import pytest

from smtrading.common.errors import SMTError
from smtrading.lab.runner import data_start, lab_period

TODAY = date(2026, 12, 5)


def test_sviluppo_end_clipped_to_holdout():
    start, end, warn = lab_period("sviluppo", date(2020, 1, 1), date(2026, 12, 4), TODAY)
    assert (start, end) == (date(2020, 1, 1), date(2025, 12, 5))
    assert warn and "ultimi 12 mesi" in warn[0]


def test_sviluppo_inside_development_period_unchanged():
    assert lab_period("sviluppo", date(2020, 1, 1), date(2024, 1, 1), TODAY) == (
        date(2020, 1, 1), date(2024, 1, 1), [])


def test_sviluppo_entirely_in_holdout_refused():
    with pytest.raises(SMTError) as e:
        lab_period("sviluppo", date(2026, 1, 1), date(2026, 6, 1), TODAY)
    assert "ultimi 12 mesi" in e.value.message


def test_holdout_is_the_last_year():
    assert lab_period("holdout", None, None, TODAY) == (date(2025, 12, 6), TODAY, [])


def test_data_start_covers_warmup_in_trading_days():
    assert data_start(date(2024, 3, 1), 0) == date(2024, 3, 1)
    assert data_start(date(2024, 3, 1), 250) <= date(2023, 2, 21)
