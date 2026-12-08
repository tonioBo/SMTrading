"""Option prices: never a synthesized side, no ghost book, marks at mid or bid, quality
checks of their own (spec opzioni §5, §7)."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.engine.models import OrderSide, OrderType
from smtrading.engine.pricing import effective_bid_ask, fair_view, fill_price, market_price
from smtrading.marketdata import quality
from smtrading.marketdata.types import Quote
from smtrading.valuation.service import option_mark

D = Decimal
TS = datetime(2026, 12, 8, 16, tzinfo=UTC)


def _q(bid, ask, last, provider="alpaca_options"):
    return Quote("AAPL270115C00200000", bid, ask, last, TS, provider)


def test_option_without_bid_never_sells():
    view = fair_view(_q(None, D("2.40"), D("2.30")), synthesize=False)
    with pytest.raises(SMTError) as e:
        market_price(OrderSide.sell, view, slippage_bps=0, default_spread_bps=50)
    assert e.value.code == ErrorCode.PROVIDER_UNAVAILABLE and "bid" in e.value.message
    bid, ask = effective_bid_ask(view, 50)
    assert ask == D("2.40") and bid == 0  # a sell limit (bid >= limit) never triggers
    # a buy still works on the ask
    assert market_price(OrderSide.buy, view, slippage_bps=0, default_spread_bps=50) == D("2.40")


def test_option_without_ask_never_buys():
    view = fair_view(_q(D("2.30"), None, D("2.35")), synthesize=False)
    with pytest.raises(SMTError):
        market_price(OrderSide.buy, view, slippage_bps=0, default_spread_bps=50)
    bid, ask = effective_bid_ask(view, 50)
    assert bid == D("2.30") and not ask <= D("1000000")  # a buy limit never triggers
    # the default (stocks): the side is synthesized as today
    stock = fair_view(Quote("AAPL", D("199.9"), None, D("200"), TS, "fake"))
    assert effective_bid_ask(stock, 20)[1] > D("199.9")


def test_option_wide_book_fills_on_book_side():
    q = _q(D("1.00"), D("2.00"), D("1.50"))  # 67 % wide: normal for an option
    view = fair_view(q, synthesize=False)
    assert (view.bid, view.ask) == (D("1.00"), D("2.00"))
    price = fill_price(OrderType.limit, OrderSide.buy, view, limit_price=D("2.10"),
                       slippage_bps=0, default_spread_bps=0, tick=D("0.01"))
    assert price == D("2.00")
    price = fill_price(OrderType.limit, OrderSide.sell, view, limit_price=D("0.90"),
                       slippage_bps=0, default_spread_bps=0, tick=D("0.01"))
    assert price == D("1.00")


def test_mark_mid_when_tight_bid_when_wide():
    assert option_mark(D("2.00"), D("2.20"), D("2.5"), D(0)) == D("2.10")
    # spread 1.00 on a mid of 1.50 (67 % > 50 %): the bid
    assert option_mark(D("1.00"), D("2.00"), D("1.8"), D(0)) == D("1.00")


def test_mark_intrinsic_without_bid():
    assert option_mark(None, D("0.10"), None, D(0)) == D(0)
    assert option_mark(None, D("6.00"), D("5"), D("5.50")) == D("5.50")
    assert option_mark(None, D("5.00"), None, D("5.50")) == D("5.00")  # never above the ask
    assert option_mark(None, None, None, D(0)) == D(0)


def test_big_jump_not_suspect_for_options():
    ctx = quality.Context(ref=quality.Seen(D("2.00"), at=1000.0))
    q = _q(D("2.90"), D("3.10"), D("3.00"))  # +50 %
    assert quality.problems(q, "us_option", ctx, now=1010.0) == []
    assert quality.problems(q, "us_equity", ctx, now=1010.0) == [quality.JUMP]
    crossed = _q(D("3.20"), D("3.00"), None)
    assert quality.problems(crossed, "us_option", ctx, now=1010.0) == [quality.INVALID_BOOK]
    zero = _q(D("0"), D("0"), D("0"))
    assert quality.problems(zero, "us_option", None, now=1010.0) == [quality.INVALID_BOOK]
