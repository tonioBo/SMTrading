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

There is no second-reading confirmation of a real stop: a stop (real or simulated)
fires on the first quote that is a price for this rule and is through its trigger, and
waits, without firing, on a quote that is no price. Because that wait is silent, the
processor logs a WARNING when a real stop is through its trigger on the raw quote
(`stop_through_raw`: a side of the book or an old trade) while the rule gives no price
(rilettura 15/12 points 4 and 5).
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


def stop_through_raw(order: OrderView, quote) -> bool:
    """Whether a stop is through its trigger on any raw figure of `quote` (bid, ask or
    last, however old or alone): only to warn that it waits, never to decide."""
    if str(getattr(order.type, "value", order.type)) not in _STOP_TYPES:
        return False
    for price in (quote.bid, quote.ask, quote.last):
        if price is not None and evaluate(order, price, price).action not in (
                TriggerAction.none, TriggerAction.update_trail):
            return True
    return False
