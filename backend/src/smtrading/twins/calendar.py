"""When a twin evaluates a market's day (pure).

An exchange (a market with a calendar): the most recent session that has started; once it
has closed for EVAL_DELAY (the daily bar is final at the providers: `bar_close`'s grace is
at most 20 minutes) its local date is due, until the next session opens (then that one is
the most recent: a session never evaluated in time is skipped, never traded late).
Holidays and the admin's manual closures have no session: nothing is due on them, and the
orders of the last session wait for the next open. CRYPTO: the UTC day before, from 00:00
UTC + EVAL_DELAY (its daily bar closes at midnight UTC); FX the same, Monday to Friday
only.

So, with the default delay: NYSE / NASDAQ at 16:30 New York time (22:30 in Rome, earlier
on early closes), MTA / XETRA / EURONEXT_PARIS at 18:00 in Rome (17:30 close + 30
minutes), CRYPTO and FX at 00:30 UTC."""

from datetime import UTC, date, datetime, time, timedelta

from smtrading.instruments.market_hours import CALENDARS, local_date, session_on

EVAL_DELAY = timedelta(minutes=30)
# a symbol whose bar of the day is still missing this long after the close is left out
# (the others are evaluated); before, the evaluation waits for it
DATA_WAIT = timedelta(hours=3)
_LOOKBACK_DAYS = 15
_WEEKDAYS_FX = 5


def due_day(market: str, now: datetime) -> tuple[date, datetime] | None:
    """(the day to evaluate, its close in UTC), or None when nothing is due now."""
    if market in CALENDARS:
        day = local_date(market, now)
        for _ in range(_LOOKBACK_DAYS):
            try:
                s = session_on(market, day)
            except ValueError:  # outside the calendar's window
                return None
            if s is not None and s[0] <= now:
                return (day, s[1]) if s[1] + EVAL_DELAY <= now else None
            day -= timedelta(days=1)
        return None
    if market not in ("CRYPTO", "FX"):
        return None
    day = (now.astimezone(UTC) - EVAL_DELAY).date() - timedelta(days=1)
    if market == "FX" and day.weekday() >= _WEEKDAYS_FX:
        return None
    return day, datetime.combine(day + timedelta(days=1), time(0), UTC)


def bar_day(market: str, ts: datetime) -> date:
    """The date a daily bar stands for: a stamp at 00:00 UTC names its UTC date, any
    other the exchange's local date (as `marketdata.bar_close`)."""
    utc = ts.astimezone(UTC)
    if utc.time() == time(0) or market not in CALENDARS:
        return utc.date()
    return local_date(market, ts)
