"""When a source may be read again (pure): after a failure the wait doubles, 15 minutes, 30, 1 h, 2 h, 4 h, at most
MAX_MIN (a broken or changed feed is asked less and less, and never holds the others); after a good reading a source
slower than the collection (`Fonte.ogni_min`) waits its own interval. {falliti, dopo (ISO)} per source, in the job's
state; None: at the next collection."""

from datetime import UTC, datetime, timedelta
from typing import Any

from smtrading.fontieu.fonti import OGNI_MIN, Fonte

MAX_MIN = 360


def prossima(f: Fonte, esito: dict[str, Any], prima: dict[str, Any] | None, now: datetime) -> dict[str, Any] | None:
    """The wait after `esito` ({voci, nuove, errore}) given the previous one."""
    if not esito.get("errore"):
        return {"falliti": 0, "dopo": (now + timedelta(minutes=f.ogni_min)).isoformat()} if f.ogni_min > OGNI_MIN else None
    n = prima.get("falliti") if isinstance(prima, dict) else 0
    n = (n if isinstance(n, int) and n > 0 else 0) + 1
    wait = min(max(f.ogni_min, OGNI_MIN) * 2 ** min(n - 1, 10), MAX_MIN)
    return {"falliti": n, "dopo": (now + timedelta(minutes=wait)).isoformat()}


def in_attesa(stato: Any, now: datetime) -> bool:
    try:
        dopo = datetime.fromisoformat(stato["dopo"])
    except (TypeError, KeyError, ValueError):
        return False
    return now < (dopo if dopo.tzinfo else dopo.replace(tzinfo=UTC))
