"""Fee per lot (spec opzioni §9): `fee = fixed + per_lot × lots + notional × pct`, then
min/max; 0 per lot leaves every existing rule unchanged."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal

from smtrading.fees.broker_presets import PRESETS
from smtrading.fees.calculator import FeeRuleData, compute_trade_fee
from smtrading.fees.models import FeeScope, FeeSide

D = Decimal


def rule(**kw) -> FeeRuleData:
    for k in ("fixed", "pct", "min_fee", "max_fee"):
        if isinstance(kw.get(k), str):
            kw[k] = D(kw[k])
    base = {"id": uuid.uuid4(), "scope": FeeScope.global_, "scope_ref": None,
            "side": FeeSide.both, "currency": "EUR", "fixed": D(0), "pct": D(0),
            "min_fee": None, "max_fee": None, "tiers": None, "fx_pct": D(0), "priority": 0,
            "active": True, "created_at": datetime.now(UTC)}
    return FeeRuleData(**{**base, **kw})


DEFAULT = rule(fixed="1", pct="0.1", min_fee="1", max_fee="20")


def test_per_lot_added():
    r = rule(per_lot=D("0.0403"), currency="USD")
    assert compute_trade_fee(r, D("150"), lots=D(3)) == D("0.12")  # 0.1209
    assert compute_trade_fee(r, D("150")) == D("0")  # no lots: nothing


def test_min_max_apply_after_per_lot():
    r = rule(per_lot=D("0.65"), min_fee="1", max_fee="5")
    assert compute_trade_fee(r, D("100"), lots=D(1)) == D("1.00")
    assert compute_trade_fee(r, D("100"), lots=D(20)) == D("5.00")
    assert compute_trade_fee(r, D("100"), lots=D(4)) == D("2.60")


def test_zero_per_lot_unchanged_for_stocks():
    # golden values of today's calculator
    assert compute_trade_fee(DEFAULT, D("500")) == D("1.50")
    assert compute_trade_fee(DEFAULT, D("500"), lots=D(7)) == D("1.50")
    assert compute_trade_fee(DEFAULT, D("100000")) == D("20.00")


def test_alpaca_preset_has_options_entry():
    entries = {e.asset_class: e for e in PRESETS["alpaca"].entries}
    opt = entries["us_option"]
    assert (opt.pct, opt.fixed, opt.fx_pct, opt.per_lot, opt.currency) == (
        0, 0, 0, D("0.0403"), "USD")
    assert "BrokFeeSched.pdf" in opt.source_note and "08/12/2026" in opt.source_note
    assert all(e.per_lot == 0 for c, e in entries.items() if c != "us_option")
