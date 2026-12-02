"""The backtests' session-close exit (pure): an intraday portfolio holds nothing overnight,
because SMTrading closes its positions `day_close_minutes` before the session end.

For each bar of a symbol on an exchange with a calendar (half days and the admin's manual
closures included, `market_hours.session_on`), with `ts` its start and `ts + step` its end:
- "open": inside its session and ending at or before the cutoff (session close - minutes):
  entries allowed;
- "last": the last "open" bar of its session: a position still held exits at its close;
- "closed": after the cutoff, before the open or on a day without a session (holiday):
  no entries.
Markets without a calendar (CRYPTO, FX) have no session: `session_plan` returns None.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta

from smtrading.instruments.market_hours import CALENDARS, local_date, session_on
from smtrading.marketdata.types import Bar

OPEN, LAST, CLOSED = "open", "last", "closed"
TRADABLE = frozenset({OPEN, LAST})
EXIT_REASON = "session_close"


@dataclass(frozen=True)
class SessionClose:
    minutes: int  # before the session close
    step: timedelta  # the bars' duration
    markets: Mapping[str, str]  # symbol -> market


def session_plan(bars: list[Bar], market: str, minutes: int, step: timedelta
                 ) -> list[str] | None:
    """One label per bar (sorted by ts), or None for a market without a calendar."""
    if market not in CALENDARS:
        return None
    sessions: dict[date, tuple | None] = {}
    out: list[str] = []
    last_of: dict[date, int] = {}
    for i, b in enumerate(bars):
        day = local_date(market, b.ts)
        if day not in sessions:
            try:
                sessions[day] = session_on(market, day)
            except ValueError:  # outside the calendar's window
                sessions[day] = None
        s = sessions[day]
        if s is not None and s[0] <= b.ts and b.ts + step <= s[1] - timedelta(minutes=minutes):
            out.append(OPEN)
            last_of[day] = i
        else:
            out.append(CLOSED)
    for i in last_of.values():
        out[i] = LAST
    return out


def plans(bars_by_symbol: Mapping[str, list[Bar]], sc: SessionClose | None,
          warnings: list[str]) -> dict[str, list[str] | None]:
    """The plan of every symbol (bars sorted by ts); a warning per symbol without one."""
    out: dict[str, list[str] | None] = {}
    if sc is None:
        return dict.fromkeys(bars_by_symbol)
    for sym, bars in bars_by_symbol.items():
        out[sym] = session_plan(bars, sc.markets.get(sym, ""), sc.minutes, sc.step)
        if out[sym] is None:
            warnings.append(f"session_close_not_applicable:{sym}")
    return out


__all__ = ["CLOSED", "EXIT_REASON", "LAST", "OPEN", "TRADABLE", "SessionClose", "plans",
           "session_plan"]
