"""eToro's own prices of a link's positions («prezzo eToro», 11/12/2026): display only.

eToro keeps quoting some instruments when their exchange is closed (Xetra ETFs in the
evening) and values its positions at its own `closeRate`; SMTrading marks at the market
price. So that the portal shows the numbers of the eToro app, every account read that
already happens (GET pnl, `_EtoroProtocol._read_portfolio`: live reconciliation, broker
sync, cash movements) leaves the `unrealizedPnL.closeRate` of each position whose
instrument is mapped to one of our symbols in Redis (`key(link_id)`: one JSON value per
link, replaced at every read, expiring after TTL_S). No request of its own, ever.

`fresh` reads them back only when the read is younger than MAX_AGE_S; valuation
(`value_portfolio(..., broker_marks=True)`, `portfolio_composition`) uses them for the
positions of the portfolios linked to that link, and only when `usable` (near the market
mark: a unit mismatch, e.g. pence, never moves a value). They never enter the market-data
layer: no quote, bar, signal, backtest, risk check or order price sees them.

Everything here fails open: a Redis error, a missing or invalid rate, an unmapped
instrument just leaves the market mark (logged at debug)."""

import asyncio
import json
import logging
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from uuid import UUID

log = logging.getLogger(__name__)

MAX_AGE_S = 15 * 60  # an eToro rate read longer ago than this is not used
TTL_S = 3600
MAX_DEVIATION = Decimal("0.2")  # of the market mark: farther, the eToro rate is not used
REDIS_TIMEOUT_S = 2.0

_default = None  # the process's Redis (`install`): the adapters hold none


def install(redis) -> None:
    """The Redis the adapters write to (set by the api and the worker; None: off)."""
    global _default
    _default = redis


def key(link_id: UUID) -> str:
    return f"etoro:marks:{link_id}"


def _rate(value: object) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        rate = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return rate if rate.is_finite() and rate > 0 else None


def extract(positions: list, reverse: dict[int, str]) -> dict[str, dict]:
    """symbol -> {"rate", "ts"} of the positions whose instrument id is mapped (`reverse`)
    and whose `unrealizedPnL.closeRate` is a positive finite number."""
    out: dict[str, dict] = {}
    for p in positions:
        if not isinstance(p, dict):
            continue
        pnl = p.get("unrealizedPnL")
        if not isinstance(pnl, dict):
            continue
        try:
            iid = int(p.get("instrumentID", p.get("instrumentId")))
        except (TypeError, ValueError):
            continue
        symbol = reverse.get(iid)
        rate = _rate(pnl.get("closeRate"))
        if symbol is None or rate is None:
            continue
        ts = pnl.get("timestamp")
        out[symbol] = {"rate": str(rate), "ts": ts if isinstance(ts, str) else None}
    return out


async def record(link_id: UUID | None, marks: dict[str, dict], *, read_at: datetime,
                 redis=None) -> None:
    """The rates of one account read of `link_id`, replacing the previous ones."""
    redis = redis if redis is not None else _default
    if redis is None or link_id is None:
        return
    try:
        await asyncio.wait_for(redis.set(key(link_id), json.dumps(
            {"read_at": read_at.astimezone(UTC).isoformat(), "marks": marks}), ex=TTL_S),
            REDIS_TIMEOUT_S)
    except Exception:  # never breaks the read that carries them
        log.debug("eToro marks of link %s not cached", link_id, exc_info=True)


async def fresh(redis, link_id: UUID | None, *, now: datetime | None = None
                ) -> dict[str, Decimal]:
    """symbol -> eToro rate of the link's last read, when younger than MAX_AGE_S; {}
    otherwise (and on any error)."""
    if redis is None or link_id is None:
        return {}
    try:
        raw = await asyncio.wait_for(redis.get(key(link_id)), REDIS_TIMEOUT_S)
        if raw is None:
            return {}
        data = json.loads(raw)
        read_at = datetime.fromisoformat(data["read_at"])
        age = ((now or datetime.now(UTC)) - read_at).total_seconds()
        if age > MAX_AGE_S or age < -60:
            log.debug("eToro marks of link %s too old (%.0f s): market marks", link_id, age)
            return {}
        out = {}
        for symbol, entry in (data.get("marks") or {}).items():
            rate = _rate(entry.get("rate")) if isinstance(entry, dict) else None
            if rate is not None:
                out[str(symbol)] = rate
        return out
    except Exception:  # the market mark stays
        log.debug("eToro marks of link %s unreadable", link_id, exc_info=True)
        return {}


def usable(rate: Decimal, market_mark: Decimal) -> bool:
    """The eToro rate is near enough to the market mark to be the same price."""
    if market_mark <= 0:
        return False
    return abs(rate - market_mark) <= market_mark * MAX_DEVIATION
