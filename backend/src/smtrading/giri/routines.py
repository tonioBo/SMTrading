"""The seven controlled routines (owner 16/12/2026): their Paperclip ids (the explicit allowlist
of `paperclip.routine_run`: SMTrading may start these and nothing else), titles, the role of the
agent they wake and the schedule copied from their Paperclip trigger, which is switched off when
the control goes live (the procedure: ~/smtrading-tools/settimana-1612/giri.md).

The first fire of the local day of each agent always starts, without the control (owner
16/12): the Risk Manager's 09:00, the Portfolio Manager's 09:05."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from smtrading.paperclip import cycles

RISK_MANAGER = "risk_manager"
PORTFOLIO_MANAGER = "portfolio_manager"
AGENT_NAMES = {RISK_MANAGER: "Risk Manager", PORTFOLIO_MANAGER: "Portfolio Manager"}
TZ = "Europe/Rome"


@dataclass(frozen=True)
class Controlled:
    routine_id: str
    title: str
    role: str
    cron: str
    tz: str = TZ


CONTROLLED: tuple[Controlled, ...] = (
    Controlled("6a677712-b5a8-463e-a7f1-a51575b22db1", "Sentinella rischio (oraria)", RISK_MANAGER,
               "0 9,11,13,15,16,17,19,21,22 * * 1-5"),
    Controlled("c280b745-dfb9-4453-822f-f45444b37128", "Sentinella portafogli (oraria)", PORTFOLIO_MANAGER,
               "5 10-16,18-20 * * 1-5"),
    Controlled("51a1ce56-501a-45ae-aa18-59369ee49907", "Ciclo del mattino (09:05)", PORTFOLIO_MANAGER,
               "5 9 * * 1-5"),
    Controlled("f08e0995-d944-4552-9649-6adc94d8090c", "Ciclo apertura USA (15:35)", PORTFOLIO_MANAGER,
               "35 15 * * 1-5"),
    Controlled("acc489b5-25e0-4f8c-b35c-b8bf4498d132", "Pre-chiusura UE (17:05)", PORTFOLIO_MANAGER,
               "5 17 * * 1-5"),
    Controlled("ea882e1e-02c1-4888-ab1a-fe4461cff212", "Pre-chiusura USA (21:05)", PORTFOLIO_MANAGER,
               "5 21 * * 1-5"),
    Controlled("2632a4d9-0cf5-4f65-8a4a-8277803e299d", "Chiusura USA (serale)", PORTFOLIO_MANAGER,
               "15 22 * * 1-5"),
)
BY_ID = {c.routine_id: c for c in CONTROLLED}
ROUTINE_IDS = frozenset(BY_ID)


def fires(c: Controlled, start: datetime, end: datetime) -> list[datetime]:
    """The fires of `c` in [start, end) (UTC aware)."""
    return cycles.fires(c.cron, c.tz, start, end)


def day_bounds(day: date, tz: str = TZ) -> tuple[datetime, datetime]:
    zone = ZoneInfo(tz)
    start = datetime.combine(day, time(0), zone)
    return start.astimezone(UTC), (start + timedelta(days=1)).astimezone(UTC)


def local_day(t: datetime, tz: str = TZ) -> date:
    return t.astimezone(ZoneInfo(tz)).date()


def day_fires(role: str, day: date) -> list[tuple[datetime, Controlled]]:
    """Every fire of the local `day` of the routines waking `role`, in time order."""
    start, end = day_bounds(day)
    return sorted(((f, c) for c in CONTROLLED if c.role == role for f in fires(c, start, end)),
                  key=lambda x: (x[0], x[1].routine_id))


def first_of_day(c: Controlled, fire: datetime) -> bool:
    """Whether `fire` is the first fire of its local day among the routines of the same agent."""
    found = day_fires(c.role, local_day(fire))
    return bool(found) and found[0][0] == fire and found[0][1].routine_id == c.routine_id
