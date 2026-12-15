"""The one rule for every money decision taken on a quote (pure: no DB, no IO).

Who uses it: the processor's triggers and fills (`processor._evaluate`), the placement of
an order (`service._activate_order`: the immediate evaluation of a stop, a limit, a
trailing reference; `place_bracket_order`'s reference and drift), BrokerSync's last look
before sending a triggered synthetic limit (`sync._marketable`). Review 15/12 area 6: the
rules lived in the processor only, so a stop placed by an agent at the open (14/12 MSI:
bid 504.50 alone, no trade yet) fired at placement on a price the processor refused.

A quote is no price (None) when:
- it is older than the asset class's stale threshold, or the quality guard marked it
  `suspect`;
- an option without a bid and an ask (an option keeps its own book otherwise, spec
  opzioni §5);
- without a usable trade: a book wider than MAX_SPREAD or crossed (any provider), one side
  alone from a GHOST_BOOK_PROVIDERS feed (Alpaca IEX), any book of a LAST_ONLY_PROVIDERS
  feed (Yahoo), no side at all.
A trade is usable when it is not older than the stale threshold (`Quote.last_ts`, else the
quote's own time): Alpaca carries yesterday's trade forward on today's quotes.
With a usable trade the view is `pricing.fair_view`'s, and a wide book of any provider
gives the trade alone.

`trade_confirms` is the confirmation of a real stop (a portfolio linked to a broker): a
usable trade at or through its trigger. Without it a stop fires only when the book stays
through it on two readings at least CONFIRM_AFTER_S apart (`processor`), never at
placement.
"""

from dataclasses import replace
from datetime import datetime
from decimal import Decimal

from smtrading.common.errors import SMTError
from smtrading.engine.pricing import (
    GHOST_BOOK_PROVIDERS,
    LAST_ONLY_PROVIDERS,
    QuoteView,
    effective_bid_ask,
    fair_view,
)
from smtrading.engine.triggers import OrderView, TriggerAction, evaluate
from smtrading.marketdata.quality import is_wide

# a real stop seen through on the book alone fires when the book is still through it on a
# quote stamped at least this many seconds after the first reading's: a lone glitch of the
# book is gone by then (the ghosts of 24/11, 07/12, 14/12 were single ticks or no price at
# all), a genuine fall is still there; BrokerSync sends every 2 s, so the cost of a real stop
# is 3-5 s. A trade through the stop fires at once.
CONFIRM_AFTER_S = 3

_STOP_TYPES = ("stop", "stop_limit", "trailing_stop")


def usable_last(quote, now: datetime, stale_s: float) -> Decimal | None:
    """The quote's last trade when it is not older than `stale_s` (its own time when the
    provider gives it, else the quote's)."""
    if quote.last is None:
        return None
    at = getattr(quote, "last_ts", None) or quote.ts
    return None if (now - at).total_seconds() > stale_s else quote.last


def decision_view(quote, *, option: bool, now: datetime, stale_s: float) -> QuoteView | None:
    """The view a money decision may act on, or None (see the module)."""
    if (now - quote.ts).total_seconds() > stale_s or quote.suspect is not None:
        return None
    if option:
        if quote.bid is None and quote.ask is None:
            return None
        return fair_view(quote, synthesize=False)
    last = usable_last(quote, now, stale_s)
    if last is None and quote.last is not None:
        quote = replace(quote, last=None, last_ts=None)
    if last is None:
        one_side = (quote.bid is None) != (quote.ask is None)
        if (
            (quote.bid is None and quote.ask is None)
            or is_wide(quote)
            or quote.provider in LAST_ONLY_PROVIDERS
            or (one_side and quote.provider in GHOST_BOOK_PROVIDERS)
        ):
            return None
    view = fair_view(quote)
    if view.bid is not None and view.ask is not None and is_wide(quote):
        view = QuoteView(None, None, last, quote.ts)  # the other providers' wide book
    return view


def decision_bid_ask(quote, *, option: bool, now: datetime, stale_s: float,
                     spread_bps: int) -> tuple[Decimal, Decimal] | None:
    """`decision_view`'s bid/ask (a missing side synthesised), or None."""
    view = decision_view(quote, option=option, now=now, stale_s=stale_s)
    if view is None:
        return None
    try:
        return effective_bid_ask(view, spread_bps)
    except SMTError:
        return None


def needs_confirmation(order_type) -> bool:
    """A stop of a real portfolio (stop, stop-limit, trailing stop) waits for a confirmation."""
    return str(getattr(order_type, "value", order_type)) in _STOP_TYPES


def trade_confirms(order: OrderView, quote, now: datetime, stale_s: float) -> bool:
    """A fresh, unsuspected quote whose usable trade alone fires `order`."""
    if (now - quote.ts).total_seconds() > stale_s or quote.suspect is not None:
        return False
    last = usable_last(quote, now, stale_s)
    if last is None:
        return False
    return evaluate(order, last, last).action not in (TriggerAction.none,
                                                      TriggerAction.update_trail)
