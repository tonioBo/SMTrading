"""When a source may be read again (pure). After a failure the wait doubles, 15 minutes, 30, 1 h, 2 h, 4 h, at most
MAX_MIN (a broken or changed feed is asked less and less, and never holds the others); a connection or a server down
(`guasto` «connessione», «server») at most MAX_RETE_MIN, and its count is not carried over to the feed's own failures;
our own failure (`guasto` «nostro»: the archive not written) and the whole collection without network (`rete_nostra`)
no wait at all. After a good reading a source slower than the collection (`Fonte.ogni_min`) waits its own interval.

Stored per source in the job's state: {falliti, dopo (ISO), url, accensione, guasto}; None: at the next collection. The
wait counts only for the address it was born with and for the same switching on (`settings.accensioni`), and never
beyond MAX_MIN from now (a clock that was ahead)."""

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from smtrading.fontieu.fonti import OGNI_MIN, Fonte

MAX_MIN = 360
MAX_RETE_MIN = 60
RETE = ("connessione", "server")
NOSTRO = "nostro"


def _sua(stato: Any, f: Fonte, accensione: int) -> bool:
    return isinstance(stato, dict) and stato.get("url") == f.url and stato.get("accensione") == accensione


def prossima(f: Fonte, esito: dict[str, Any], prima: dict[str, Any] | None, now: datetime, *,
             accensione: int = 0) -> dict[str, Any] | None:
    """The wait after `esito` ({voci, nuove, errore, guasto?}) given the previous one."""
    guasto = esito.get("guasto")
    if not esito.get("errore"):
        n, wait = 0, f.ogni_min
        if wait <= OGNI_MIN:
            return None
    elif guasto == NOSTRO:
        return None
    else:
        stesso = _sua(prima, f, accensione) and (prima.get("guasto") in RETE) == (guasto in RETE)
        n = prima.get("falliti") if stesso else 0
        n = (n if isinstance(n, int) and n > 0 else 0) + 1
        wait = min(max(f.ogni_min, OGNI_MIN) * 2 ** min(n - 1, 10), MAX_RETE_MIN if guasto in RETE else MAX_MIN)
    return {"falliti": n, "dopo": (now + timedelta(minutes=wait)).isoformat(), "url": f.url, "accensione": accensione,
            "guasto": guasto}


def in_attesa(stato: Any, f: Fonte, now: datetime, *, accensione: int = 0) -> bool:
    if not _sua(stato, f, accensione):
        return False
    try:
        dopo = datetime.fromisoformat(stato["dopo"])
    except (TypeError, KeyError, ValueError):
        return False
    dopo = dopo if dopo.tzinfo else dopo.replace(tzinfo=UTC)
    return now < dopo <= now + timedelta(minutes=MAX_MIN)


def rete_nostra(letti: Iterable[tuple[str, dict[str, Any]]]) -> bool:
    """[(site, outcome)] of one collection: two sites or more and none could be connected to — the network down is ours."""
    letti = list(letti)
    return len({sito for sito, _ in letti}) > 1 and all(e.get("guasto") == "connessione" for _, e in letti)
