"""Look-ahead and determinism checks of lab strategy runs."""

from datetime import date, timedelta

from smtrading.lab.checks import compare, cutoffs, verdict

DAYS = [date(2021, 1, 4) + timedelta(days=i) for i in range(0, 3 * 365, 1)
        if (date(2021, 1, 4) + timedelta(days=i)).weekday() < 5]
SEED = "ab" * 32


def test_cutoffs_reproducible_and_cover_years():
    a = cutoffs(DAYS, SEED)
    assert a == cutoffs(DAYS, SEED)
    assert a != cutoffs(DAYS, "cd" * 32)
    assert len(a) >= 12 and a == sorted(set(a))
    assert {d.year for d in a} >= {2021, 2022, 2023}
    assert set(a) <= set(DAYS[:-1])


def test_cutoffs_few_days_uses_all_but_last():
    assert cutoffs(DAYS[:5], SEED) == DAYS[:4]


def ok(signals):
    return {"status": "ok", "signals": signals, "error": None}


FULL = {"AAA": {"2024-01-02": "hold", "2024-01-03": "buy", "2024-01-04": "hold"}}


def test_compare_finds_first_difference_up_to_cutoff():
    cut = {"AAA": {"2024-01-02": "hold", "2024-01-03": "hold"}}
    assert compare(FULL, cut, date(2024, 1, 3)) == ("AAA", date(2024, 1, 3))
    assert compare(FULL, cut, date(2024, 1, 2)) is None


def test_missing_day_counts_as_hold():
    assert compare({"AAA": {"2024-01-02": "hold"}}, {"AAA": {}}, date(2024, 1, 2)) is None
    assert compare({}, {"BBB": {"2024-01-02": "buy"}}, date(2024, 1, 2)) == (
        "BBB", date(2024, 1, 2))


def test_peeking_strategy_is_caught():
    # full run says buy on 03/01 because it saw 04/01; cut at 03/01 says hold
    v = verdict({"full": ok(FULL), "again": ok(FULL),
                 "cut-2024-01-03": ok({"AAA": {"2024-01-02": "hold", "2024-01-03": "hold"}})})
    assert not v.ok and v.reason == "sbirciata"
    assert (v.symbol, v.day) == ("AAA", date(2024, 1, 3))
    assert "AAA" in v.message and "03/01/2024" in v.message and "futur" in v.message


def test_nondeterminism_is_caught():
    other = {"AAA": {**FULL["AAA"], "2024-01-04": "sell"}}
    v = verdict({"full": ok(FULL), "again": ok(other)})
    assert not v.ok and v.reason == "non_deterministico" and v.day == date(2024, 1, 4)


def test_error_in_any_run_fails():
    v = verdict({"full": ok(FULL), "again": ok(FULL),
                 "cut-2024-01-02": {"status": "error", "signals": {}, "error": "KeyError: 'x'"}})
    assert not v.ok and v.reason == "errore" and "KeyError" in v.message
    assert "02/01/2024" in v.message


def test_clean_runs_pass():
    v = verdict({"full": ok(FULL), "again": ok(FULL),
                 "cut-2024-01-02": ok({"AAA": {"2024-01-02": "hold"}})})
    assert v.ok and v.reason is None
