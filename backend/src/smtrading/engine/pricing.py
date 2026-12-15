"""Pure execution-price helpers (no DB, no IO)."""

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_DOWN, ROUND_UP, Decimal, localcontext

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.engine.models import OrderSide, OrderType
from smtrading.marketdata.quality import MAX_SPREAD, is_wide

_PREC = 60
_BPS = Decimal(10000)


@dataclass(frozen=True)
class QuoteView:
    bid: Decimal | None
    ask: Decimal | None
    last: Decimal | None
    ts: datetime
    # False for an option (spec opzioni §5): a missing side is never synthesized, a wide
    # book is traded on its sides
    synthesize: bool = True


NO_SIDE = Decimal(0)  # an option without a bid: a sell limit (bid >= limit) never triggers
NO_ASK = Decimal("Infinity")  # an option without an ask: a buy limit never triggers
OPTION_NO_BOOK = "nessun bid/ask per l'opzione"


# the providers whose wide book is a ghost (Alpaca's free IEX feed: a thin venue's top of
# book, not the market's); every other provider's book is priced on its sides
GHOST_BOOK_PROVIDERS = frozenset({"alpaca"})
# the providers whose book is never a price, only their last trade (Yahoo: bid/ask frozen
# for minutes in session while the trades move, 04/12 AMZN 253.25/255.05 with the trades
# at 252.54-253.20; crossed for days, REGN/ROP/PANW 9-11/12)
LAST_ONLY_PROVIDERS = frozenset({"yahoo"})


def crossed(quote) -> bool:
    return quote.bid is not None and quote.ask is not None and quote.bid > quote.ask


def fair_view(quote, *, synthesize: bool = True) -> QuoteView:
    """`synthesize=False` (an option): the book as it is, never a ghost. The quote (a `Quote`) as the engine prices it. From a GHOST_BOOK_PROVIDERS source,
    a book wider than
    MAX_SPREAD of its mid (an opening or thin quote, the IEX feed: 27/11 JPM bid 305.04 /
    ask 338.63, last 324.17) is no price: with a last trade only the last is kept (the
    sides are then synthesised from it at the default spread, `effective_bid_ask`), the
    rule of the processor's triggers and of `valuation.mark_price`; without one, the book
    as it is. A tight quote, or a one-sided one within MAX_SPREAD of the last, is unchanged; a
    farther one-sided quote keeps only the last. The kept last is clamped into
    [bid, ask]: a stale last outside the book never gives a better-than-book fill nor
    holds back (or fires) a stop the book does not. A crossed book (bid > ask, any
    provider) and a LAST_ONLY_PROVIDERS book give their last trade alone, when there is
    one. Money decisions go through `engine.quote_guard`, which adds the age, `suspect`
    and the books that are no price at all."""
    if not synthesize:
        return QuoteView(quote.bid, quote.ask, quote.last, quote.ts, synthesize=False)
    if quote.last is not None and (
            crossed(quote) or getattr(quote, "provider", None) in LAST_ONLY_PROVIDERS):
        # a crossed book is no price (any provider), nor a Yahoo book: the last decides
        return QuoteView(None, None, quote.last, quote.ts)
    if getattr(quote, "provider", None) in GHOST_BOOK_PROVIDERS and quote.last is not None:
        if quote.bid is not None and quote.ask is not None and is_wide(quote):
            return QuoteView(None, None, min(max(quote.last, quote.bid), quote.ask), quote.ts)
        # one side only, farther than MAX_SPREAD from the last trade: a ghost too (07/12
        # MCK bid 1005.73, no ask, last 1081.79 fired a stop at 1021.25); the last decides
        side = quote.bid if quote.ask is None else quote.ask if quote.bid is None else None
        if side is not None and abs(side - quote.last) > quote.last * MAX_SPREAD:
            return QuoteView(None, None, quote.last, quote.ts)
    return QuoteView(quote.bid, quote.ask, quote.last, quote.ts)


def effective_bid_ask(q: QuoteView, default_spread_bps: int) -> tuple[Decimal, Decimal]:
    """Bid/ask, synthesising a missing side.

    - from `last`: last -+ last * bps / 2 / 10000;
    - without `last`, or when the side synthesised from `last` would cross (or touch)
      the side that is present: the present side -+ present * bps / 10000 (full spread).
    A synthesised side never crosses the present one.

    A view with `synthesize=False` (an option) keeps the book: a missing bid is NO_SIDE (0),
    a missing ask NO_ASK (infinity), so a limit never triggers on the missing side;
    without both PROVIDER_UNAVAILABLE.
    """
    if not q.synthesize:
        if q.bid is None and q.ask is None:
            raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE, OPTION_NO_BOOK)
        return (q.bid if q.bid is not None else NO_SIDE,
                q.ask if q.ask is not None else NO_ASK)
    with localcontext() as ctx:
        ctx.prec = _PREC
        bid, ask, last = q.bid, q.ask, q.last
        if bid is not None and ask is not None:
            return bid, ask
        frac = Decimal(default_spread_bps) / _BPS
        half = last * frac / 2 if last is not None else None
        if bid is None and ask is None:
            if last is None:
                raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE, "quote has no usable price")
            return last - half, last + half
        if bid is None:
            if last is None or last - half >= ask:
                return ask * (1 - frac), ask
            return last - half, ask
        if last is None or last + half <= bid:
            return bid, bid * (1 + frac)
        return bid, last + half


def market_price(
    side: OrderSide, q: QuoteView, *, slippage_bps: int, default_spread_bps: int
) -> Decimal:
    if not q.synthesize:  # an option: only the book's own side (spec opzioni §5)
        if side == OrderSide.buy and q.ask is None:
            raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE, "nessun ask per l'opzione: "
                                                           "non si compra")
        if side == OrderSide.sell and q.bid is None:
            raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE, "nessun bid per l'opzione: "
                                                           "non si vende")
    bid, ask = effective_bid_ask(q, default_spread_bps)
    with localcontext() as ctx:
        ctx.prec = _PREC
        slip = Decimal(slippage_bps) / _BPS
        if side == OrderSide.buy:
            return ask * (1 + slip)
        return bid * (1 - slip)


def round_to_tick(price: Decimal, tick: Decimal, side: OrderSide) -> Decimal:
    """Round to a tick multiple: up for buys, down for sells."""
    mode = ROUND_UP if side == OrderSide.buy else ROUND_DOWN
    with localcontext() as ctx:
        ctx.prec = _PREC
        steps = (price / tick).quantize(Decimal(1), rounding=mode)
        return steps * tick


def fill_price(
    order_type: OrderType,
    side: OrderSide,
    q: QuoteView,
    *,
    limit_price: Decimal | None,
    slippage_bps: int,
    default_spread_bps: int,
    tick: Decimal,
) -> Decimal:
    raw = market_price(side, q, slippage_bps=slippage_bps, default_spread_bps=default_spread_bps)
    price = round_to_tick(raw, tick, side)
    if order_type in (OrderType.limit, OrderType.stop_limit):
        if limit_price is None:
            raise SMTError(ErrorCode.INVALID_ORDER, "limit price required")
        # never worse than the limit (clamp after rounding)
        price = min(price, limit_price) if side == OrderSide.buy else max(price, limit_price)
    return price


def notional_to_qty(notional: Decimal, price: Decimal, lot: Decimal) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = _PREC
        lots = (notional / price / lot).quantize(Decimal(1), rounding=ROUND_DOWN)
        qty = lots * lot
    if qty <= 0:
        raise SMTError(ErrorCode.INVALID_ORDER, "notional too small for one lot")
    return qty
