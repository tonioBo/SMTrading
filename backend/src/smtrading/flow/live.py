"""The live river, one recipe for the portal page (`admin.routes_flow`) and the TV screen
(`tv.display.flow_screen`), so the two draw the same flows (Matteo 04/12):

    live_map(session)                      the map with the agent ↔ agent links of the
                                           exchanges read from Paperclip
    live_window(build, session, redis, window, now)
                                           a window's summary or tools, with the exchanges
                                           between agents of the window
    paperclip_pulses(agents, exchanges, now)
                                           the Paperclip runs (Paperclip → agent) and the
                                           exchanges between agents of the last
                                           PULSES_LIVE, oldest first: the impulses the page
                                           launches beside the database's events
    agent_states(agents)                   {agent node: Paperclip status} (the agents' rings)

Only real data: every piece comes from `flow.map`, `flow.summary`, `flow.agents`,
`flow.exchanges` (Paperclip down: no pulses, no links, no states)."""

from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.common.config import get_settings
from smtrading.flow.exchanges import exchanges_between, flow_exchanges
from smtrading.flow.map import flow_map
from smtrading.flow.summary import Window, window_bounds

# the Paperclip runs and exchanges older than this are history, not drawn live (the
# portal page's RUNS_LIVE_MS: the river keeps 15 minutes)
PULSES_LIVE = timedelta(minutes=15)


async def live_map(session: AsyncSession) -> dict:
    exchanges = await flow_exchanges(session)  # the agent ↔ agent pairs that talked
    return await flow_map(session, agent_links=exchanges["links"])


async def live_window(build: Callable[..., Awaitable[dict]], session: AsyncSession, redis,
                      window: Window, now: datetime) -> dict:
    """`build` (flow_summary or flow_tools) of `window` before `now`, with the exchanges
    between agents of the window (from Paperclip, cached)."""
    since, _, _ = window_bounds(window, now, get_settings().tz)
    extra = await exchanges_between(session, since, now)
    return await build(session, window=window, now=now, extra=extra, redis=redis)


def paperclip_pulses(agents: dict[str, Any], exchanges: dict[str, Any],
                     now: datetime) -> list[dict]:
    since = now - PULSES_LIVE
    recent = [e for e in [*agents.get("runs", []), *exchanges.get("exchanges", [])]
              if e["ts"] >= since]
    return sorted(recent, key=lambda e: (e["ts"], e["id"]))


def agent_states(agents: dict[str, Any]) -> dict[str, Any]:
    """{available, states: {agent node: status}} (the page maps the status to a ring)."""
    if not agents.get("available"):
        return {"available": False, "states": {}}
    return {"available": True,
            "states": {a["key"]: a["status"] for a in agents.get("agents", []) if a["status"]}}
