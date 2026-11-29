"""The cost guard of the automatic rules (pure part): the round-trip cost of a rule from
the fee rules of each side, the minimum target (MIN_TARGET_COST_MULTIPLE times the cost)
and the Italian refusal with the numbers."""
import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from smtrading.autorules.costs import (
    MIN_TARGET_COST_MULTIPLE,
    check_target,
    round_trip,
    too_close_message,
)
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.fees.calculator import FeeRuleData, Tier
from smtrading.fees.models import FeeScope, FeeSide

D = Decimal


def fee(**kw) -> FeeRuleData:
    base = {"id": uuid.uuid4(), "scope": FeeScope.global_, "scope_ref": None,
            "side": FeeSide.both, "currency": "USD", "fixed": D(0), "pct": D(0),
            "min_fee": None, "max_fee": None, "tiers": None, "fx_pct": D(0), "priority": 0,
            "active": True, "created_at": datetime.now(UTC)}
    base.update(kw)
    return FeeRuleData(**base)


ALPACA_CRYPTO = fee(pct=D("0.25"))
ALPACA_STOCKS = fee()


def test_multiple_is_three():
    assert MIN_TARGET_COST_MULTIPLE == 3


def test_alpaca_crypto_round_trip_and_minimum():
    est = round_trip(ALPACA_CRYPTO, ALPACA_CRYPTO, notional=D(1000))
    assert est.cost_pct == D("0.5")
    assert est.min_target_pct == D("1.5")
    assert est.fixed_included


def test_alpaca_stocks_cost_nothing():
    est = round_trip(ALPACA_STOCKS, ALPACA_STOCKS, notional=None)
    assert est.cost_pct == 0 and est.min_target_pct == 0
    check_target(D("0.05"), est)  # no refusal


def test_fixed_fee_as_share_of_the_notional():
    # 1 fixed + 0.1% on 500: 1.5 per side = 0.3%; round trip 0.6%
    est = round_trip(fee(fixed=D(1), pct=D("0.1")), fee(fixed=D(1), pct=D("0.1")),
                     notional=D(500))
    assert est.cost_pct == D("0.6") and est.min_target_pct == D("1.8")


def test_min_and_max_fee_apply_on_the_notional():
    small = round_trip(fee(pct=D("0.1"), min_fee=D(2)), fee(pct=D("0.1"), min_fee=D(2)),
                       notional=D(1000))
    assert small.cost_pct == D("0.4")  # 2 per side on 1000
    big = round_trip(fee(pct=D(1), max_fee=D(5)), fee(pct=D(1), max_fee=D(5)),
                     notional=D(1000))
    assert big.cost_pct == D("1")  # 5 per side on 1000


def test_sides_can_differ():
    est = round_trip(fee(pct=D("0.1")), fee(pct=D("0.3")), notional=None)
    assert est.cost_pct == D("0.4")


def test_tiers_follow_the_notional_and_the_first_tier_without_one():
    tiers = (Tier(up_to=D(1000), pct=D("0.3")), Tier(up_to=None, pct=D("0.1")))
    assert round_trip(fee(tiers=tiers), fee(tiers=tiers), notional=D(5000)).cost_pct == D("0.2")
    assert round_trip(fee(tiers=tiers), fee(tiers=tiers), notional=None).cost_pct == D("0.6")


def test_without_notional_only_the_percent_part_counts():
    est = round_trip(fee(fixed=D(1), pct=D("0.1"), min_fee=D(1)),
                     fee(fixed=D(1), pct=D("0.1"), min_fee=D(1)), notional=None)
    assert est.cost_pct == D("0.2") and not est.fixed_included


def test_fixed_part_skipped_when_the_currency_is_unknown():
    # the notional is given in the instrument's currency and no rate is at hand
    est = round_trip(fee(fixed=D(1), pct=D("0.1"), currency="EUR"),
                     fee(fixed=D(1), pct=D("0.1"), currency="EUR"), notional=None)
    assert est.cost_pct == D("0.2") and not est.fixed_included


def test_message_with_the_numbers():
    est = round_trip(ALPACA_CRYPTO, ALPACA_CRYPTO, notional=D(1000))
    assert too_close_message(D("0.5"), est) == (
        "Obiettivo +0,50% troppo vicino: i costi di andata e ritorno stimati sono 0,50%, "
        "serve almeno +1,50% (tre volte i costi).")


def test_minimum_shown_rounded_up():
    est = round_trip(fee(pct=D("0.1234")), fee(pct=D("0.1234")), notional=None)
    msg = too_close_message(D("0.5"), est)
    assert "sono 0,25%" in msg and "almeno +0,75%" in msg  # 0.7404 rounded up


def test_check_target_refuses_below_and_accepts_at_the_minimum():
    est = round_trip(ALPACA_CRYPTO, ALPACA_CRYPTO, notional=None)
    with pytest.raises(SMTError) as e:
        check_target(D("0.5"), est)
    assert e.value.code == ErrorCode.INVALID_ORDER
    assert e.value.details["field"] == "params.target_pct"
    assert e.value.details["param"] == "target_pct"
    assert e.value.details["min_target_pct"] == "1.50"
    assert e.value.details["round_trip_cost_pct"] == "0.50"
    check_target(D("1.5"), est)
    check_target(D("2"), est)
