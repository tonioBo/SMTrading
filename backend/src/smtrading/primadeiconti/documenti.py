"""The hook to the company documents of use n. 6 (branch feat/uso6-documenti-societari), resolved at call time so the
two branches merge independently: while its module is absent, or when it fails, the card simply has no document
cards (the SEC filings SMTrading already keeps still come from `calendar_events`).

Contract expected from use n. 6 (AGGANCIO, «module:function»; change the constant if the module has another name):

    async def schede_recenti(session: AsyncSession, symbol: str, *, giorni: int) -> list[dict]
        each dict: {"titolo": str, "data": "YYYY-MM-DD", "tipo": str | None, "sintesi": str | None,
                    "link": str | None}
"""

import importlib
import logging
from typing import Any

log = logging.getLogger(__name__)

AGGANCIO = "smtrading.documenti.schede:schede_recenti"
MAX_DOCUMENTI = 6
CAMPI = ("titolo", "data", "tipo", "sintesi", "link")
TESTO_MAX = 600


def _clean(d: Any) -> dict[str, Any] | None:
    if not isinstance(d, dict) or not isinstance(d.get("titolo"), str) or not d["titolo"].strip():
        return None
    out: dict[str, Any] = {}
    for k in CAMPI:
        v = d.get(k)
        out[k] = str(v)[:TESTO_MAX] if v is not None else None
    return out


async def documenti_recenti(session: Any, symbol: str, *, giorni: int) -> list[dict[str, Any]]:
    """Use n. 6's document cards of `symbol` in the last `giorni` days; [] when its module is absent or fails."""
    mod_name, _, fn_name = AGGANCIO.partition(":")
    try:
        mod = importlib.import_module(mod_name)
    except ImportError:
        return []
    fn = getattr(mod, fn_name, None)
    if fn is None:
        return []
    try:
        raw = await fn(session, symbol, giorni=giorni)
    except Exception:
        log.warning("prima dei conti: company documents of %s not readable", symbol, exc_info=True)
        return []
    out = [c for c in (_clean(d) for d in (raw or [])) if c is not None]
    return out[:MAX_DOCUMENTI]
