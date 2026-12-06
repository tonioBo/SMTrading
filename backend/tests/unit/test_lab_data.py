"""Data for the cage: the day each row became known, and the size caps."""

from datetime import UTC, date, datetime

import pytest

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.lab import data as lab_data


@pytest.mark.parametrize("obs,period,freq,expected", [
    (date(2024, 3, 15), "2024-03-15", "giornaliera", date(2024, 3, 16)),
    (date(2024, 3, 1), "2024-03", "mensile", date(2024, 4, 30)),
    (date(2024, 1, 1), "2024-Q1", "trimestrale", date(2024, 4, 30)),
    (date(2023, 1, 1), "2023", "annuale", date(2024, 1, 30)),
    (date(2024, 3, 4), "2024-03-04", "settimanale", date(2024, 3, 11)),
    (date(2024, 3, 1), None, "mensile", date(2024, 4, 30)),
])
def test_macro_known_at_end_of_period_plus_lag(obs, period, freq, expected):
    assert lab_data.macro_known_at(obs, period, freq).date() == expected


def test_event_values_known_at():
    when = datetime(2024, 5, 3, 12, 30, tzinfo=UTC)
    preview, actual = lab_data.event_known_at(when, date(2024, 5, 3),
                                              datetime(2024, 4, 20, tzinfo=UTC))
    assert preview == datetime(2024, 4, 20, tzinfo=UTC) and actual == when
    preview, actual = lab_data.event_known_at(None, date(2024, 5, 3),
                                              datetime(2024, 5, 10, tzinfo=UTC))
    assert preview.date() == date(2024, 5, 2) and actual.date() == date(2024, 5, 3)


def test_known_at_of_other_sets():
    assert lab_data.sentiment_known_at(date(2024, 1, 1)).date() == date(2024, 1, 2)
    h = datetime(2024, 1, 1, 10, tzinfo=UTC)
    assert lab_data.prediction_known_at(h) == datetime(2024, 1, 1, 11, tzinfo=UTC)
    assert lab_data.bar_known_at(date(2024, 1, 1)).date() == date(2024, 1, 1)


def test_caps_refuse_big_jobs():
    with pytest.raises(SMTError) as e:
        lab_data.check_caps({"bars_1d": lab_data.MAX_ROWS + 1})
    assert e.value.code == ErrorCode.INVALID_ORDER
    assert "dati troppo grandi" in e.value.message and "bars_1d" in e.value.message
    lab_data.check_caps({"bars_1d": lab_data.MAX_ROWS})
    assert lab_data.MAX_BYTES == 30 * 2**30


def test_heavy_file_names_match_the_cage():
    assert lab_data.HEAVY == ("bars_1m", "ticks")
    assert lab_data.heavy_file("AAPL") == "AAPL.parquet"
    assert lab_data.heavy_file("EUR/USD") == "EUR%2FUSD.parquet"
    assert "/" not in lab_data.heavy_file("../X")


def test_every_light_set_has_its_own_cap():
    """I-9: news, macro, sentiment, predictions, events are capped per set before fetching."""
    cap = lab_data.MAX_LIGHT_ROWS
    assert cap == 5_000_000
    lab_data.check_caps({"bars_1d": lab_data.MAX_ROWS, "news": cap, "predictions": cap})
    with pytest.raises(SMTError) as e:
        lab_data.check_caps({"bars_1d": 10, "news": cap + 1})
    assert "dati troppo grandi" in e.value.message and "news" in e.value.message
