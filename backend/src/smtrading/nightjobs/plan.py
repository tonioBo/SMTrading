"""When the night jobs run (pure): the night's bounds and a job's planned starts.

The night of the page «Lavori notturni» is NIGHT_FROM to NIGHT_TO in Rome (22:00 → 08:00): the
latest one that has started (in the afternoon, the one that ended this morning). A job's
`Plan` is a local start time in its own zone (Rome, New York for the US close, UTC for the
jobs that follow the UTC day), optionally a window end, the weekdays of the start date (Monday
= 0) or a day of the month; a periodic job (`every`) covers the whole night."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from zoneinfo import ZoneInfo

ROME = ZoneInfo("Europe/Rome")
NEW_YORK = ZoneInfo("America/New_York")
NIGHT_FROM, NIGHT_TO = time(22, 0), time(8, 0)
POINT = timedelta(minutes=10)  # the bar of a job planned at a point in time
HORIZON_DAYS = 40  # next_start looks this far ahead (a monthly job)


@dataclass(frozen=True)
class Night:
    start: datetime  # aware, UTC (so that end - start is the real length)
    end: datetime

    @property
    def date(self) -> date:
        """The Rome date of the evening."""
        return self.start.astimezone(ROME).date()

    @property
    def morning(self) -> date:
        return self.end.astimezone(ROME).date()


def night_from(evening: date) -> Night:
    """The night that starts on the Rome evening `evening`."""
    return Night(datetime.combine(evening, NIGHT_FROM, ROME).astimezone(UTC),
                 datetime.combine(evening + timedelta(days=1), NIGHT_TO, ROME).astimezone(UTC))


def night_of(now: datetime) -> Night:
    """The latest night that has started at `now`."""
    local = now.astimezone(ROME)
    evening = local.date() if local.time() >= NIGHT_FROM else local.date() - timedelta(days=1)
    return night_from(evening)


@dataclass(frozen=True)
class Plan:
    at: time
    until: time | None = None
    tz: tzinfo = ROME
    weekdays: frozenset[int] | None = None  # of the start date in `tz`; None: every day
    monthday: int | None = None
    every: timedelta | None = None  # periodic: always on through the night


def _due(plan: Plan, d: date) -> bool:
    if plan.weekdays is not None and d.weekday() not in plan.weekdays:
        return False
    return plan.monthday is None or d.day == plan.monthday


def occurrences(plan: Plan, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
    """The planned (start, end) in UTC whose start is in [start, end)."""
    if plan.every is not None:
        return [(start.astimezone(UTC), end.astimezone(UTC))]
    zone = plan.tz
    d = start.astimezone(zone).date() - timedelta(days=1)
    last = end.astimezone(zone).date()
    out = []
    while d <= last:
        if _due(plan, d):
            s = datetime.combine(d, plan.at, zone)
            if plan.until is None:
                e = s + POINT
            else:
                e = datetime.combine(d, plan.until, zone)
                if e <= s:
                    e = datetime.combine(d + timedelta(days=1), plan.until, zone)
            if start <= s < end:
                out.append((s.astimezone(UTC), e.astimezone(UTC)))
        d += timedelta(days=1)
    return out


def next_start(plan: Plan, now: datetime) -> datetime | None:
    """The first planned start after `now` (None for a periodic job: always on)."""
    if plan.every is not None:
        return None
    occ = occurrences(plan, now + timedelta(microseconds=1), now + timedelta(days=HORIZON_DAYS))
    return occ[0][0] if occ else None
