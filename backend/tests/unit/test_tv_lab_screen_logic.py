"""«Sperimentatore» on the TV: a failed trial's reason in one line (never a traceback), the
next nightly run, the strategies grouped by state, the key metrics only."""
from datetime import UTC, datetime

from smtrading.tv.lab_screen import group_of, key_metrics, next_night, one_line

TRACEBACK = (
    "RUN_ERROR: Traceback (most recent call last):\n"
    '  File "/job/strategy.py", line 12, in signals\n'
    "    x = 1 / 0\n"
    "ZeroDivisionError: division by zero\n"
)


def test_one_line_keeps_the_exception_of_a_traceback_only():
    assert one_line(TRACEBACK) == "ZeroDivisionError: division by zero"
    assert "File" not in one_line(TRACEBACK)


def test_one_line_drops_the_code_and_cuts_long_text():
    assert one_line("INVALID_ORDER: la strategia usa informazioni future.\nseconda riga") == (
        "la strategia usa informazioni future.")
    long = one_line("x" * 500)
    assert len(long) == 140 and long.endswith("…")
    assert one_line(None) is None and one_line("  \n ") is None


def test_key_metrics_keep_return_drawdown_trades():
    m = {"total_return_pct": "4.2", "max_drawdown_pct": "3.1", "trades": 12, "sharpe": "1.1",
         "exposure_pct": "40"}
    assert key_metrics(m) == {"total_return_pct": "4.2", "max_drawdown_pct": "3.1", "trades": 12}
    assert key_metrics(None) is None and key_metrics("x") is None


def test_groups_in_prova_attive_scartate():
    assert group_of("in_prova") == "in_prova"
    assert {group_of(s) for s in ("sperimentale", "new", "new_reale")} == {"attive"}
    assert {group_of(s) for s in ("respinta", "ritirata")} == {"scartate"}


def test_next_night_is_tonight_at_22_40_or_the_next_run_day():
    # Tuesday 08/12 15:00 Rome: tonight
    tue = datetime(2026, 12, 8, 14, 0, tzinfo=UTC)
    assert next_night(tue, has_crypto=False).isoformat() == "2026-12-08T22:40:00+01:00"
    # Tuesday 23:00 Rome: tomorrow
    late = datetime(2026, 12, 8, 22, 0, tzinfo=UTC)
    assert next_night(late, has_crypto=False).isoformat() == "2026-12-09T22:40:00+01:00"
    # Friday 23:00 Rome: Monday, unless a strategy trades crypto (every day)
    fri = datetime(2026, 12, 11, 22, 0, tzinfo=UTC)
    assert next_night(fri, has_crypto=False).isoformat() == "2026-12-14T22:40:00+01:00"
    assert next_night(fri, has_crypto=True).isoformat() == "2026-12-12T22:40:00+01:00"
