"""What the two prediction-market sources (`kalshi`, `polymarket`) share for `get_predictions`:
the topics, the implied probability of a market from its prices and the item the agents read.

The probability of YES is the mid of the best bid and ask when the spread is at most
`MAX_MID_SPREAD` (Polymarket's own rule for the price it displays), else the last traded
price, else the mid anyway; prices are in dollars on a 0-1 scale. Numbers leave as strings
(the other data sources' convention), the volume of the last 24 hours as an integer in the
source's unit (Kalshi: contracts of $1 at settlement, Polymarket: USD).
"""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

# topic id -> what it covers (Italian, the tool's description and answer)
TOPICS: dict[str, str] = {
    "fed": "decisioni della Fed sui tassi nelle prossime riunioni",
    "inflazione": "inflazione USA (CPI, CPI di fondo, PCE)",
    "lavoro": "lavoro USA (nuovi posti, disoccupazione, sussidi)",
    "recessione": "recessione negli USA",
    "crescita": "crescita del PIL USA",
    "mercati": ("S&P 500 e Nasdaq-100 a fine anno, società più grande del mondo per "
                "capitalizzazione"),
}
MAX_MID_SPREAD = Decimal("0.10")
MAX_PER_EVENT = 5  # one event (e.g. 30 index ranges) never fills the whole answer
_ONE = Decimal(1)


def dec(v: Any) -> Decimal | None:
    if v is None or isinstance(v, bool) or (isinstance(v, str) and not v.strip()):
        return None
    try:
        d = Decimal(str(v))
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() else None


def implied(bid: Decimal | None, ask: Decimal | None,
            last: Decimal | None) -> tuple[Decimal | None, str | None]:
    """(probability 0-1, basis «mid» | «last») of YES, or (None, None)."""
    mid = None
    if bid is not None and ask is not None and ask > 0 and bid <= ask:
        mid = (bid + ask) / 2
        if ask - bid <= MAX_MID_SPREAD:
            return mid, "mid"
    if last is not None and 0 < last <= _ONE:
        return last, "last"
    if mid is not None:
        return mid, "mid"
    return None, None


def pct(p: Decimal) -> str:
    return format((p * 100).quantize(Decimal("0.1"), ROUND_HALF_UP), "f")


def item(*, source: str, question: str, event: str, prob: Decimal, basis: str,
         volume_24h: Decimal | None, unit: str, close: str | None, url: str,
         outcome: str | None = None) -> dict:
    out = {"question": question, "source": source, "event": event,
           "probability_pct": pct(prob), "price_basis": basis,
           "volume_24h": int(volume_24h.to_integral_value(ROUND_HALF_UP))
           if volume_24h is not None else 0,
           "volume_unit": unit, "close_date": (close or "")[:10] or None, "url": url}
    if outcome and outcome.strip().lower() != "yes":
        out["outcome"] = outcome  # the probability is of this outcome, not of «Yes»
    return out


def rank(items: list[dict], limit: int) -> list[dict]:
    """By 24h volume, at most `MAX_PER_EVENT` markets of one event, at most `limit`."""
    per_event: dict[str, int] = {}
    out = []
    for it in sorted(items, key=lambda x: -x["volume_24h"]):
        n = per_event.get(it["event"], 0)
        if n >= MAX_PER_EVENT:
            continue
        per_event[it["event"]] = n + 1
        out.append(it)
        if len(out) >= limit:
            break
    return out
