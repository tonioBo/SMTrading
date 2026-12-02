"""Which connector served a request, and when: the pulses of the connectors on the «Fiume
dei flussi» (a connector → «Prezzi» or → «Fonti dati»).

One Redis stream (`STREAM`), one entry per real outbound call: the market-data router's
provider calls (`marketdata.router`, after the rate limit admitted them: a cache hit or a
refused token calls nobody) and every data-source read of the agents' tools
(`datasources.gateway`). Entry fields: `c` the connector, `w` what it gave (the router's
capability, `read` for a data source), `o` ok | error. The entry id is its time (ms), so
the river reads a window with one XRANGE; entries older than KEEP are trimmed on write
(the replay reaches back 24 h, «oggi» since midnight). Stream ticks (websockets) are not
calls and are not recorded. Redis errors never block a call (fail open, logged)."""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

log = logging.getLogger(__name__)

STREAM = "flow:served"
KEEP = timedelta(hours=26)
OK, ERROR = "ok", "error"
READ = "read"  # a data source's read (the gateway knows no capability)


@dataclass(frozen=True)
class Served:
    id: str  # the stream entry id, "<ms>-<seq>"
    ts: datetime
    connector: str
    what: str
    outcome: str


_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def _ms(t: datetime) -> int:
    return (t - _EPOCH) // timedelta(milliseconds=1)


def _s(v) -> str:
    return v.decode() if isinstance(v, bytes) else str(v)


async def record(redis, connector: str, what: str, ok: bool, now: datetime | None = None
                 ) -> None:
    """One call of `connector` (`what`: the capability, or READ), ended ok or in error.
    The entry's time is Redis's clock; `now` (tests, a replayed past) sets it instead."""
    entry_id = f"{_ms(now)}-*" if now is not None else "*"
    now = now or datetime.now(UTC)
    try:
        await redis.xadd(STREAM, {"c": connector, "w": str(what), "o": OK if ok else ERROR},
                         id=entry_id, minid=str(_ms(now - KEEP)), approximate=True)
    except Exception:
        log.warning("flow: call of %s not recorded", connector, exc_info=True)


async def read(redis, since: datetime, until: datetime, limit: int) -> list[Served]:
    """The calls with `since < ts <= until` (ms precision), the `limit` oldest. Redis down:
    none (the river shows the rest)."""
    lo = _ms(since) + 1  # ts > since: the first whole ms after it
    hi = _ms(until)
    if lo > hi or limit <= 0:
        return []
    try:
        rows = await redis.xrange(STREAM, min=str(lo), max=str(hi), count=limit)
    except Exception:
        log.warning("flow: connector calls unreadable", exc_info=True)
        return []
    out = []
    for raw_id, fields in rows:
        eid = _s(raw_id)
        f = {_s(k): _s(v) for k, v in fields.items()}
        out.append(Served(eid, datetime.fromtimestamp(int(eid.split("-")[0]) / 1000, UTC),
                          f.get("c", "?"), f.get("w", ""), f.get("o", OK)))
    return out
