"""The one rule for every money decision on a quote (engine.quote_guard, review 15/12 area 6):
the processor, the placement of an order and BrokerSync read a quote the same way.

The real cases: 14/12 MSI (bid 504.50 alone, no trade yet, stop 538.50: sold at 551.79),
07/12 MCK (bid 1005.73 alone, last 1081.79, stop 1021.25: sold at 1079.07), 04/12 AMZN on
Yahoo (bid/ask frozen at 253.25/255.05 for 11 minutes while the trades went 252.54-253.20),
the crossed Yahoo books of REGN/ROP/PANW (9-11/12)."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import pytest

from smtrading.engine.models import OrderSide, OrderStatus, OrderType
from smtrading.engine.pricing import fair_view
from smtrading.engine.quote_guard import (
    decision_bid_ask,
    decision_view,
    stop_through_raw,
    usable_last,
)
from smtrading.engine.triggers import OrderView
from smtrading.marketdata.quality import is_wide, price_of
from smtrading.marketdata.types import Quote

NOW = datetime(2026, 12, 14, 14, 30, 29, tzinfo=UTC)
STALE_S = 120
SPREAD = 2


def quote(bid=None, ask=None, last=None, *, provider="alpaca", ts=NOW, last_ts=None,
          suspect=None):
    return Quote(symbol="X", bid=None if bid is None else D(bid),
                 ask=None if ask is None else D(ask), last=None if last is None else D(last),
                 ts=ts, provider=provider, suspect=suspect, last_ts=last_ts)


def ba(q, *, option=False, now=NOW):
    return decision_bid_ask(q, option=option, now=now, stale_s=STALE_S, spread_bps=SPREAD)


def stop_sell(stop):
    return OrderView(type=OrderType.stop, side=OrderSide.sell, status=OrderStatus.pending,
                     limit_price=None, stop_price=D(stop), trail_pct=None, trail_amount=None,
                     trail_ref_price=None)


# -- the shapes that are no price ----------------------------------------------------------

def test_msi_one_iex_bid_alone_before_any_trade_is_no_price():
    assert ba(quote("504.50")) is None
    assert ba(quote(ask="604.58")) is None


def test_mck_one_iex_bid_alone_far_from_the_trade_gives_the_trade():
    bid, ask = ba(quote("1005.73", last="1081.79"))
    assert bid > D("1021.25") and ask > bid


def test_a_wide_book_without_a_trade_is_no_price_from_any_provider():
    assert ba(quote("504.50", "589.61")) is None
    assert ba(quote("90", "110", provider="etoro")) is None


def test_a_wide_book_with_a_trade_gives_the_trade_from_any_provider():
    for provider in ("alpaca", "etoro", "fake"):
        bid, _ = ba(quote("90", "110", "100", provider=provider))
        assert D("99.98") < bid < D(100)


def test_a_stale_quote_or_a_suspect_one_is_no_price():
    assert ba(quote("99.9", "100", "99.95", ts=NOW - timedelta(seconds=STALE_S + 1))) is None
    assert ba(quote("99.9", "100", "99.95", suspect="jump")) is None
    assert ba(quote("99.9", "100", "99.95", ts=NOW - timedelta(seconds=STALE_S))) is not None


def test_a_tight_book_is_the_price():
    assert ba(quote("99.90", "100.00", "99.95")) == (D("99.90"), D("100.00"))
    assert ba(quote("99.90", "100.00")) == (D("99.90"), D("100.00"))


def test_a_lone_side_of_another_provider_without_a_trade_is_still_priced():
    """eToro's book is clean (7 days, 0 one-sided ticks): a lone side keeps its synthesis."""
    bid, ask = ba(quote("100", provider="etoro"))
    assert bid == D(100) and ask > bid


# -- the trade's own age (point 11) ------------------------------------------------------

def test_a_trade_older_than_the_stale_threshold_is_no_trade():
    old = NOW - timedelta(hours=17)
    assert usable_last(quote("1019", last="1025", last_ts=old), NOW, STALE_S) is None
    assert usable_last(quote("1019", last="1025", last_ts=NOW), NOW, STALE_S) == D(1025)
    # no trade time known: the quote's own (eToro, Yahoo, the simulator)
    assert usable_last(quote("1019", last="1025", provider="etoro"), NOW, STALE_S) == D(1025)


def test_a_ghost_bid_within_one_percent_of_yesterdays_trade_is_no_price():
    """Point 2 (a): MCK, stop 1020, a lone bid 1019 next to a trade of the day before at
    1025: fair_view keeps the bid (within 1 %); without the trade's age the stop fired."""
    old = NOW - timedelta(hours=17)
    assert ba(quote("1019", last="1025", last_ts=old)) is None
    bid, _ = ba(quote("1019", last="1025", last_ts=NOW - timedelta(seconds=5)))
    assert bid == D(1019)  # a fresh trade next to the bid: the bid is the market


# -- crossed and frozen books (point 3) --------------------------------------------------

def test_a_crossed_book_is_wide():
    assert is_wide(quote("1045.82", "1000"))
    assert not is_wide(quote("99.90", "100"))


def test_a_crossed_book_gives_the_trade_and_without_one_is_no_price():
    v = fair_view(quote("1045.82", "1000", "1041", provider="etoro"))
    assert (v.bid, v.ask, v.last) == (None, None, D(1041))
    bid, ask = ba(quote("1045.82", "1000", "1041", provider="etoro"))
    assert bid < D(1041) < ask
    assert ba(quote("1045.82", "1000", provider="etoro")) is None
    assert price_of(quote("490.88", "457.35", "470")) == D(470)


def test_a_yahoo_book_is_never_the_price_its_trade_is():
    """04/12 AMZN in session: Yahoo's bid/ask frozen at 253.25/255.05 (bid above the trades
    at 252.54): the trade decides. Without a trade a Yahoo book alone is no price."""
    v = fair_view(quote("253.25", "255.05", "252.54", provider="yahoo"))
    assert (v.bid, v.ask, v.last) == (None, None, D("252.54"))
    bid, _ = ba(quote("253.25", "255.05", "252.54", provider="yahoo"))
    assert bid < D("253.0")  # a sell stop at 253 fires, as the market was under it
    assert ba(quote("253.25", "255.05", provider="yahoo")) is None
    assert ba(quote("253.25", provider="yahoo")) is None


# -- options keep their own book ------------------------------------------------------------

def test_an_option_keeps_its_book_and_waits_without_one():
    assert ba(quote(), option=True) is None
    assert ba(quote("1.0", "1.6"), option=True) == (D("1.0"), D("1.6"))
    assert ba(quote("1.0", "1.6", ts=NOW - timedelta(seconds=STALE_S + 1)), option=True) is None


def test_decision_view_is_the_view_of_decision_bid_ask():
    v = decision_view(quote("1005.73", last="1081.79"), option=False, now=NOW,
                      stale_s=STALE_S)
    assert (v.bid, v.ask, v.last) == (None, None, D("1081.79"))


# -- a real stop through its trigger on a quote that is no price (rilettura 15/12 p. 4-5) ---
# (no two-reading confirmation exists: the processor only warns, the decision is the rule's)

@pytest.mark.parametrize("q", [
    quote("1005.73", last="1081.79"),  # 07/12 MCK: the lone bid is through
    quote("504.50"),  # 14/12 MSI-like: a lone bid through
    quote("1015", "1015.2"),  # a book through the stop, no trade
    quote("1030", "1030.2", "1018", last_ts=NOW - timedelta(hours=17)),  # an old trade through
])
def test_a_stop_through_on_any_raw_figure(q):
    assert stop_through_raw(stop_sell("1021.25"), q)


@pytest.mark.parametrize("q", [quote("1030"), quote("1030", "1030.2", "1029"), quote()])
def test_a_stop_not_through_or_without_figures(q):
    assert not stop_through_raw(stop_sell("1021.25"), q)


def test_only_stops_are_looked_at():
    limit = OrderView(type=OrderType.limit, side=OrderSide.sell, status=OrderStatus.pending,
                      limit_price=D("1000"), stop_price=None, trail_pct=None,
                      trail_amount=None, trail_ref_price=None)
    assert not stop_through_raw(limit, quote("1015", "1015.2"))
