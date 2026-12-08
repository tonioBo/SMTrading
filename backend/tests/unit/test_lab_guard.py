"""The Sperimentatore's usage guard (lab.guard): the threshold over which the nightly research
stops (default 70, an integer 30–100) and the last report of the subscription's usage and of
the guard's state (written by the host guard; a future usage fetcher can push the same numbers)."""
from datetime import UTC, datetime, timedelta

import pytest

from smtrading.common.errors import SMTError
from smtrading.lab import guard

NOW = datetime(2026, 12, 8, 21, 0, tzinfo=UTC)
T = NOW.isoformat()


@pytest.mark.parametrize("value", [30, 70, 100])
def test_parse_threshold_accepts_integers_30_to_100(value):
    assert guard.parse_threshold(value) == value


@pytest.mark.parametrize("value", [29, 101, 0, -5, 70.5, "70", True, None, [70]])
def test_parse_threshold_rejects_the_rest(value):
    with pytest.raises(SMTError) as e:
        guard.parse_threshold(value)
    assert "30" in e.value.message and "100" in e.value.message


@pytest.mark.parametrize("raw,want", [
    (None, 70), ({}, 70), ({"threshold": 85}, 85), ({"threshold": 12}, 70),
    ({"threshold": "x"}, 70), ("junk", 70),
])
def test_stored_threshold_falls_back_to_the_default(raw, want):
    assert guard.stored_threshold(raw) == want


def test_clean_report_keeps_the_known_fields_and_stamps_the_check():
    s = guard.clean_report({"week_pct": 72.4, "week_resets_at": "2026-12-11T09:00:00+00:00",
                            "five_hour_pct": 12, "five_hour_resets_at": "2026-12-08T23:00:00+00:00",
                            "fetched_at": "2026-12-08T20:50:00+00:00", "state": "pausa",
                            "since": "2026-12-08T20:40:00+00:00", "reason": "settimana 72% >= 70%",
                            "extra": "dropped"}, None, NOW)
    assert s == {"week_pct": 72.4, "week_resets_at": "2026-12-11T09:00:00+00:00",
                 "five_hour_pct": 12, "five_hour_resets_at": "2026-12-08T23:00:00+00:00",
                 "fetched_at": "2026-12-08T20:50:00+00:00", "state": "pausa",
                 "since": "2026-12-08T20:40:00+00:00", "reason": "settimana 72% >= 70%",
                 "paused_for": None, "checked_at": T}


def test_clean_report_since_carried_or_stamped():
    first = guard.clean_report({"week_pct": 75, "state": "pausa"}, None, NOW)
    assert first["since"] == T                                     # a new pause: now
    later = NOW + timedelta(minutes=20)
    again = guard.clean_report({"week_pct": 76, "state": "pausa"}, first, later)
    assert again["since"] == T                                     # the same pause: kept
    back = guard.clean_report({"week_pct": 20, "state": "attiva"}, again, later)
    assert back["since"] == later.isoformat()                      # a change: now


def test_a_usage_only_report_keeps_the_guard_state():
    """A future fetcher pushes the numbers only: the guard's state and reason stay."""
    first = guard.clean_report({"week_pct": 75, "state": "pausa", "reason": "r"}, None, NOW)
    later = NOW + timedelta(minutes=5)
    nums = guard.clean_report({"week_pct": 77, "five_hour_pct": 30,
                               "fetched_at": later.isoformat()}, first, later)
    assert nums["state"] == "pausa" and nums["since"] == T and nums["reason"] == "r"
    assert nums["week_pct"] == 77 and nums["fetched_at"] == later.isoformat()
    assert guard.clean_report({"week_pct": 5}, None, NOW)["state"] is None


@pytest.mark.parametrize("body", [
    {"week_pct": 50, "state": "boh"},
    {"week_pct": -1},
    {"week_pct": 100.5},
    {"week_pct": "50"},
    {"five_hour_pct": 101},
    {"week_pct": 50, "state": "attiva", "since": "ieri"},
    {"fetched_at": 12},
    {"week_pct": 50, "fetched_at": "2026-12-08T20:00:00"},       # without a time zone
    "not a dict",
])
def test_clean_report_rejects_bad_input(body):
    with pytest.raises(SMTError):
        guard.clean_report(body, None, NOW)


def test_clean_report_usage_may_be_unknown_and_reason_is_cut():
    s = guard.clean_report({"week_pct": None, "state": "attiva", "reason": "x" * 500}, None, NOW)
    assert s["week_pct"] is None and len(s["reason"]) == guard.REASON_MAX


def test_dto_without_a_report():
    d = guard.guard_dto(None, None, NOW)
    assert d == {"threshold": 70, "threshold_min": 30, "threshold_max": 100,
                 "five_hour_threshold": 95, "five_hour_threshold_min": 50,
                 "five_hour_threshold_max": 100, "week_pct": None,
                 "week_resets_at": None, "five_hour_pct": None, "five_hour_resets_at": None,
                 "fetched_at": None, "data_age_min": None, "data_old": True, "state": None,
                 "since": None, "reason": None, "paused_for": None, "checked_at": None,
                 "stale": True}


def test_dto_ages_fresh_and_old():
    st = guard.clean_report({"week_pct": 41, "state": "attiva",
                             "fetched_at": (NOW - timedelta(minutes=10)).isoformat()}, None, NOW)
    d = guard.guard_dto({"threshold": 80}, st, NOW + timedelta(minutes=15))
    assert d["threshold"] == 80 and d["week_pct"] == 41 and d["state"] == "attiva"
    assert d["checked_at"] == T and d["stale"] is False
    assert d["data_age_min"] == 25 and d["data_old"] is False
    old = guard.guard_dto(None, st, NOW + timedelta(minutes=21))
    assert old["data_age_min"] == 31 and old["data_old"] is True       # > 30 min: a warning
    late = guard.guard_dto(None, st, NOW + guard.STALE_AFTER + timedelta(minutes=1))
    assert late["stale"] is True                                        # the guard is not running
    assert guard.guard_dto(None, {"state": "boh", "checked_at": "x"}, NOW)["state"] is None


# --- the 5-hour threshold (owner, 08/12): default 95, an integer 50-100 ---

@pytest.mark.parametrize("value", [50, 95, 100])
def test_parse_five_hour_threshold_accepts_integers_50_to_100(value):
    assert guard.parse_five_hour_threshold(value) == value


@pytest.mark.parametrize("value", [49, 101, 0, 95.5, "95", True, None])
def test_parse_five_hour_threshold_rejects_the_rest(value):
    with pytest.raises(SMTError) as e:
        guard.parse_five_hour_threshold(value)
    assert "5 ore" in e.value.message and "50" in e.value.message and "100" in e.value.message


@pytest.mark.parametrize("raw,want", [
    (None, 95), ({}, 95), ({"threshold": 70}, 95),                  # stored before the 5 hours
    ({"threshold": 70, "five_hour_threshold": 80}, 80),
    ({"five_hour_threshold": 30}, 95), ({"five_hour_threshold": "x"}, 95), ("junk", 95),
])
def test_stored_five_hour_threshold_falls_back_to_95(raw, want):
    assert guard.stored_five_hour_threshold(raw) == want


def test_merge_settings_keeps_the_value_not_given():
    old = {"threshold": 75}
    assert guard.merge_settings(old, {"five_hour_threshold": 90}) == {
        "threshold": 75, "five_hour_threshold": 90}
    assert guard.merge_settings(old, {"threshold": 80}) == {
        "threshold": 80, "five_hour_threshold": 95}
    assert guard.merge_settings(None, {"threshold": 40, "five_hour_threshold": 60}) == {
        "threshold": 40, "five_hour_threshold": 60}


@pytest.mark.parametrize("change", [{}, {"threshold": 20}, {"five_hour_threshold": 40},
                                    {"threshold": 70, "five_hour_threshold": 101}, "x"])
def test_merge_settings_rejects_bad_or_empty_changes(change):
    with pytest.raises(SMTError):
        guard.merge_settings({"threshold": 70}, change)


def test_dto_carries_the_five_hour_threshold():
    d = guard.guard_dto({"threshold": 80, "five_hour_threshold": 90}, None, NOW)
    assert d["threshold"] == 80 and d["five_hour_threshold"] == 90


@pytest.mark.parametrize("paused_for", ["week", "five_hour"])
def test_report_paused_for_kept_while_paused(paused_for):
    s = guard.clean_report({"five_hour_pct": 96, "state": "pausa", "paused_for": paused_for},
                           None, NOW)
    assert s["paused_for"] == paused_for
    d = guard.guard_dto(None, s, NOW)
    assert d["paused_for"] == paused_for
    nums = guard.clean_report({"five_hour_pct": 97}, s, NOW)       # a usage-only report
    assert nums["paused_for"] == paused_for


def test_report_paused_for_only_with_a_pause():
    s = guard.clean_report({"state": "attiva", "paused_for": "five_hour"}, None, NOW)
    assert s["paused_for"] is None
    assert guard.guard_dto(None, {"state": "attiva", "paused_for": "five_hour"}, NOW)[
        "paused_for"] is None
    with pytest.raises(SMTError):
        guard.clean_report({"state": "pausa", "paused_for": "mese"}, None, NOW)
