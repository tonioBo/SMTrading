# ruff: noqa: C408
"""The options' own risk rules (spec opzioni §4, §8): one test per rule, on the pure check."""

from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.engine.models import OrderSide, OrderType
from smtrading.options.risk import OptionOrderFacts, check_option_order

D = Decimal
NOW = datetime(2026, 12, 8, 16, 0, tzinfo=UTC)  # 11:00 in New York


def _profile(**kw):
    base = dict(options_enabled=True, options_max_premium_trade_eur=D(200), options_max_pct=D(5),
                options_max_contracts_order=5, options_min_dte=7, options_max_dte=120,
                options_max_spread_pct=D(15), options_close_days_before=1,
                options_short_covered=False)
    return SimpleNamespace(**{**base, **kw})


def _contract(**kw):
    base = dict(expiry=date(2027, 1, 15), standard=True, tradable=True)
    return SimpleNamespace(**{**base, **kw})


FACTS = OptionOrderFacts(
    side=OrderSide.buy, order_type=OrderType.limit, qty=D(100), before=D(0),
    limit_price=D("1.50"), bid=D("1.45"), ask=D("1.50"), premium_eur=D(120), fees_eur=D("0.04"),
    options_value_eur=D(0), equity_eur=D(10000), cash_eur=D(10000), now=NOW)


def _refused(rule, profile=None, contract=None, **facts):
    with pytest.raises(SMTError) as e:
        check_option_order(profile or _profile(), contract or _contract(), replace(FACTS, **facts))
    assert e.value.details["rule"] == rule, e.value.message
    return e.value


def test_ok():
    check_option_order(_profile(), _contract(), FACTS)


def test_dte_window():
    _refused("dte", contract=_contract(expiry=date(2026, 12, 12)))  # 4 days < 7
    _refused("dte", contract=_contract(expiry=date(2027, 6, 18)))  # > 120 days
    check_option_order(_profile(options_min_dte=1), _contract(expiry=date(2026, 12, 12)), FACTS)


def test_expiry_day_open_refused():
    e = _refused("expiry_day", profile=_profile(options_min_dte=0),
                 contract=_contract(expiry=date(2026, 12, 8)))
    assert "scadenza" in e.message


def test_premium_cap_eur():
    e = _refused("max_premium", premium_eur=D("199.99"), fees_eur=D("0.05"))
    assert e.details["limit"] == "200" and e.details["value"] == "200.04"


def test_options_pct_cap():
    _refused("max_pct", options_value_eur=D(400), premium_eur=D(120))  # 520 / 10000 > 5 %
    check_option_order(_profile(), _contract(), replace(FACTS, options_value_eur=D(380)))


def test_contracts_cap():
    _refused("max_contracts", qty=D(600))
    _refused("contracts_whole", qty=D(150))


def test_spread_cap():
    _refused("spread", bid=D("1.00"), ask=D("1.50"))  # 40 % of the mid
    _refused("no_book", bid=None)


def test_cash_only_even_with_leverage():
    e = _refused("cash_only", cash_eur=D(100), equity_eur=D(10000))
    assert e.code == ErrorCode.INSUFFICIENT_BUYING_POWER


def test_naked_sell_refused():
    e = _refused("short", side=OrderSide.sell, before=D(0))
    assert e.code == ErrorCode.SHORT_NOT_ALLOWED
    assert e.message == "vendita allo scoperto di opzioni non ammessa"
    _refused("short", side=OrderSide.sell, before=D(100), qty=D(200))
    check_option_order(_profile(), _contract(), replace(FACTS, side=OrderSide.sell, before=D(200)))


def test_non_standard_open_refused():
    _refused("not_standard", contract=_contract(standard=False))
    _refused("not_tradable", contract=_contract(tradable=False))
    # closing a non-standard contract is always allowed
    check_option_order(_profile(), _contract(standard=False),
                       replace(FACTS, side=OrderSide.sell, before=D(100)))


def test_open_is_limit_only():
    _refused("limit_only", order_type=OrderType.market, limit_price=None)
