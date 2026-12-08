"""«Lavori notturni»: the night's bounds and the planned starts of a job (pure)."""

from datetime import UTC, datetime, time, timedelta

from smtrading.nightjobs.plan import (
    NEW_YORK,
    POINT,
    ROME,
    Plan,
    next_start,
    night_of,
    occurrences,
)


def rome(y, m, d, hh, mm=0) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=ROME)


def test_the_night_is_22_to_08_rome_the_latest_started():
    n = night_of(rome(2026, 12, 8, 3, 0))  # in the night of 7 → 8
    assert n.start == rome(2026, 12, 7, 22) and n.end == rome(2026, 12, 8, 8)
    assert n.date.isoformat() == "2026-12-07"
    n = night_of(rome(2026, 12, 8, 15, 0))  # afternoon: the night just ended
    assert n.start == rome(2026, 12, 7, 22)
    n = night_of(rome(2026, 12, 8, 22, 0))  # 22:00 sharp: the new night
    assert n.start == rome(2026, 12, 8, 22)
    assert n.end - n.start == timedelta(hours=10)


def test_the_night_across_a_dst_change_is_still_22_to_08_local():
    n = night_of(rome(2027, 3, 28, 5, 0))  # summer time starts at 02:00 on 28/03/2027
    assert n.start == rome(2027, 3, 27, 22) and n.end == rome(2027, 3, 28, 8)
    assert n.end - n.start == timedelta(hours=9)


def test_a_point_plan_every_day():
    n = night_of(rome(2026, 12, 8, 12))
    occ = occurrences(Plan(at=time(3, 30)), n.start, n.end)
    assert occ == [(rome(2026, 12, 8, 3, 30).astimezone(UTC),
                    (rome(2026, 12, 8, 3, 30) + POINT).astimezone(UTC))]
    occ = occurrences(Plan(at=time(22, 40)), n.start, n.end)
    assert occ[0][0] == rome(2026, 12, 7, 22, 40)


def test_a_window_across_midnight_and_the_weekdays_of_its_start():
    n = night_of(rome(2026, 12, 8, 12))  # Monday 7 evening → Tuesday 8
    win = Plan(at=time(23, 45), until=time(5, 0), weekdays=frozenset(range(5)))
    assert occurrences(win, n.start, n.end) == [
        (rome(2026, 12, 7, 23, 45).astimezone(UTC), rome(2026, 12, 8, 5, 0).astimezone(UTC))]
    sat = night_of(rome(2026, 12, 6, 12))  # Saturday 5 evening → Sunday 6
    assert occurrences(win, sat.start, sat.end) == []
    # 01:00-07:00: the start's weekday is the morning's
    morning = Plan(at=time(1, 0), until=time(7, 0), weekdays=frozenset({6}))  # Sunday
    assert occurrences(morning, sat.start, sat.end)[0][0] == rome(2026, 12, 6, 1, 0)


def test_plans_in_other_zones_and_monthly():
    n = night_of(rome(2026, 12, 8, 12))
    us = Plan(at=time(16, 30), tz=NEW_YORK, weekdays=frozenset(range(5)))
    assert occurrences(us, n.start, n.end)[0][0] == rome(2026, 12, 7, 22, 30)
    utc = Plan(at=time(0, 0), tz=UTC)
    assert occurrences(utc, n.start, n.end)[0][0] == rome(2026, 12, 8, 1, 0)
    first = Plan(at=time(4, 30), monthday=1)
    assert occurrences(first, n.start, n.end) == []
    dec1 = night_of(rome(2026, 12, 1, 12))
    assert occurrences(first, dec1.start, dec1.end)[0][0] == rome(2026, 12, 1, 4, 30)


def test_next_start():
    now = rome(2026, 12, 8, 15, 0)  # Tuesday
    assert next_start(Plan(at=time(3, 30)), now) == rome(2026, 12, 9, 3, 30)
    assert next_start(Plan(at=time(22, 40)), now) == rome(2026, 12, 8, 22, 40)
    sunday = Plan(at=time(4, 0), weekdays=frozenset({6}))
    assert next_start(sunday, now) == rome(2026, 12, 13, 4, 0)
    assert next_start(Plan(at=time(4, 30), monthday=1), now) == rome(2027, 1, 1, 4, 30)
    # a periodic job has no next start (always on)
    assert next_start(Plan(at=time(22), until=time(8), every=timedelta(minutes=20)), now) is None


def test_a_periodic_plan_covers_the_whole_night():
    n = night_of(rome(2026, 12, 8, 12))
    occ = occurrences(Plan(at=time(22), until=time(8), every=timedelta(minutes=20)),
                      n.start, n.end)
    assert occ == [(n.start.astimezone(UTC), n.end.astimezone(UTC))]
