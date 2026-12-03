"""The rule cost check: a target and a stop against the round-trip cost, commissions AND spread. Information only.

Never blocking: it refuses nothing and changes nothing. The cost guard that does refuse a rule (`autorules.costs`, owner
decision 29/11/2026) counts the commissions only and stays exactly as it is; this check adds the spread, the stop, and the
two ratios, for the MCP tool `get_target_cost_check` and as the `cost_check` field of the portal's rule creation and of the
cost preview (`GET /api/auto-rules/costs` with `target_pct`).

Round trip, in % of the order: the commission of both sides plus the bid/ask spread once (half paid on the way in, half on
the way out). The spread is the quote's (ask - bid) / mid when the router has both sides; else a rough default per asset
class (DEFAULT_SPREAD_PCT, `spread_source: "default"`). Not counted: the slippage beyond the quoted spread, the regulatory
fees on sells (Alpaca's SEC/TAF), the currency conversion fee.

Sestante's tests T0-r6 / T0-r8: with Alpaca's crypto fees (0.25 % per side) the default +0.5 % target could not win any
trade, and the automatic rules' gross edge was between -0.1 and +1.2 basis points per trade.
"""

import asyncio
import logging
from decimal import Decimal, localcontext
from typing import Any

from smtrading.autorules.costs import MIN_TARGET_COST_MULTIPLE
from smtrading.instruments.models import AssetClass
from smtrading.marketdata import quality
from smtrading.marketdata.types import Quote

log = logging.getLogger(__name__)

# Rough spreads (full bid/ask width, % of the price) when the router has no bid and ask: large US stocks trade around
# 1-2 basis points (Sestante measured about 1 bp per side on the Nasdaq-100, T0-k), smaller ones and European stocks
# wider; Alpaca's crypto book around 0.1 %; major FX pairs around 0.02 %.
DEFAULT_SPREAD_PCT: dict[AssetClass, Decimal] = {
    AssetClass.us_equity: Decimal("0.05"),
    AssetClass.eu_equity: Decimal("0.10"),
    AssetClass.crypto: Decimal("0.10"),
    AssetClass.forex: Decimal("0.02"),
}
QUOTE_TIMEOUT_S = 3.0
_PREC = 60
_Q4 = Decimal("0.0001")
_Q2 = Decimal("0.01")
NOTE = ("Information only, it never blocks a rule. round_trip_cost_pct = commission on both sides + the bid/ask spread "
        "once; slippage, regulatory and currency fees are not counted, so the real cost is higher. Sestante's tests "
        "T0-r6/T0-r8: with Alpaca crypto fees the default +0.5 % target could not win any trade, and the automatic rules' "
        "gross edge was between -0.1 and +1.2 bp per trade.")


def spread_pct(quote: Quote | None, asset_class: AssetClass) -> tuple[Decimal, str]:
    """(full spread in % of the mid, "quote" | "default"). A quote wider than the quality
    guard's MAX_SPREAD (the free Alpaca feed outside the session: 7 % on AAPL seen 03/12) is
    not a cost anyone pays: the default then, like the checks' price (quality.price_of)."""
    if quote is not None and not quote.suspect and quote.bid is not None and quote.ask is not None \
            and quote.bid > 0 and quote.ask >= quote.bid and not quality.is_wide(quote):
        with localcontext() as c:
            c.prec = _PREC
            mid = (quote.bid + quote.ask) / 2
            return (quote.ask - quote.bid) / mid * 100, "quote"
    return DEFAULT_SPREAD_PCT.get(asset_class, Decimal("0.10")), "default"


async def quote_spread(qs: Any, symbol: str, asset_class: AssetClass) -> tuple[Decimal, str]:
    """The spread from the quote source, the default when it has no bid / ask, fails or is slow."""
    try:
        quotes = await asyncio.wait_for(qs.get_quotes([symbol]), QUOTE_TIMEOUT_S)
        quote = quotes.get(symbol)
    except Exception as e:  # noqa: BLE001 - no quote: the default spread
        log.info("rule cost check, no quote for %s: %s", symbol, type(e).__name__)
        quote = None
    return spread_pct(quote if isinstance(quote, Quote) else None, asset_class)


def cost_check(commission_round_trip_pct: Decimal, spread: Decimal, spread_source: str, target_pct: Decimal,
               stop_pct: Decimal | None) -> dict:
    """The numbers; `below_3x_costs` when the target is under MIN_TARGET_COST_MULTIPLE times the round trip."""
    with localcontext() as c:
        c.prec = _PREC
        rt = commission_round_trip_pct + spread
        return {
            "commission_round_trip_pct": str(commission_round_trip_pct.quantize(_Q4)),
            "spread_pct": str(spread.quantize(_Q4)), "spread_source": spread_source,
            "round_trip_cost_pct": str(rt.quantize(_Q4)),
            "target_pct": str(target_pct), "stop_pct": None if stop_pct is None else str(stop_pct),
            "target_over_cost": str((target_pct / rt).quantize(_Q2)) if rt > 0 else None,
            "stop_over_cost": str((stop_pct / rt).quantize(_Q2)) if rt > 0 and stop_pct is not None else None,
            "multiple": str(MIN_TARGET_COST_MULTIPLE),
            "below_3x_costs": target_pct < rt * MIN_TARGET_COST_MULTIPLE,
            "note": NOTE,
        }
