"""Which connector served a request: the pulses of the connectors on the «Fiume dei flussi» (a connector → «Prezzi»
or → «Fonti dati»).

Counted per minute (`flow.pulses`, kind KIND: the connector, what it gave, ok | error), never one event per call:
the router's provider calls (`marketdata.router`, after the rate limit admitted them: a cache hit or a refused token
calls nobody), the portal's own Yahoo calls (`marketsportal.yahoo`, «Mercati» and the TV) and every data-source read
of the agents' tools (`datasources.gateway`). `what` is the router's capability, READ for a data source, the
endpoint for the portal's Yahoo calls. Stream ticks (websockets) are not calls and are not counted. Redis errors
never block a call (fail open)."""

from dataclasses import dataclass
from datetime import datetime

from smtrading.flow import pulses

KIND = pulses.CONN
OK, ERROR = pulses.OK, pulses.ERROR
READ = "read"  # a data source's read (the gateway knows no capability)


@dataclass(frozen=True)
class Served:
    id: str  # "<minute>:<connector>:<what>:<outcome>"
    ts: datetime  # the minute's end
    connector: str
    what: str
    outcome: str
    n: int  # the calls of that minute


async def record(redis, connector: str, what: str, ok: bool, now: datetime | None = None) -> None:
    """One call of `connector` (`what`: the capability, or READ), ended ok or in error, counted in its minute
    (`now`: tests, a replayed past)."""
    await pulses.add(redis, KIND, connector, str(what), ok=ok, now=now)


async def read(redis, since: datetime, until: datetime, limit: int) -> list[Served]:
    """The calls of the whole minutes ending in `since < end <= until`, one row per (minute, connector, what,
    outcome), the `limit` oldest. Redis down: none."""
    if limit <= 0:
        return []
    out = []
    for p in await pulses.read(redis, since, until, kinds={KIND}):
        if len(p.values) != 2:
            continue
        connector, what = p.values
        out.append(Served(f"{p.minute}:{connector}:{what}:{p.outcome}", p.end, connector, what, p.outcome, p.n))
    return out[:limit]
