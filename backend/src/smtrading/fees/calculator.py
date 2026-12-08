import decimal
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.common.money import quantize_money
from smtrading.fees.models import FeeScope, FeeSide

_PREC = 60


@dataclass(frozen=True)
class Tier:
    up_to: Decimal | None
    pct: Decimal


@dataclass(frozen=True)
class FeeRuleData:
    id: UUID
    scope: FeeScope
    scope_ref: str | None
    side: FeeSide
    currency: str
    fixed: Decimal
    pct: Decimal
    min_fee: Decimal | None
    max_fee: Decimal | None
    tiers: tuple[Tier, ...] | None
    fx_pct: Decimal
    priority: int
    active: bool
    created_at: datetime
    # portfolio scope only: the rule covers just this asset class (None: every class)
    asset_class: str | None = None
    # per lot of the instrument (per option contract); 0: no change for any other rule
    per_lot: Decimal = Decimal(0)


def _tier_pct(tiers: tuple[Tier, ...], notional: Decimal) -> Decimal:
    for tier in tiers:
        if tier.up_to is None or notional <= tier.up_to:
            return tier.pct
    return tiers[-1].pct


def lots_of(instrument, qty: Decimal) -> Decimal:
    """The lots a per-lot fee counts: the option contracts (qty / lot size), 0 for any other
    class (their rules have no per-lot amount)."""
    if str(getattr(instrument, "asset_class", "")) != "us_option" or not instrument.lot_size:
        return Decimal(0)
    return abs(qty) / instrument.lot_size


def compute_trade_fee(rule: FeeRuleData, notional: Decimal, lots: Decimal = Decimal(0)) -> Decimal:
    """Fee for `notional` (in the rule's currency); tier pct applies to the whole notional;
    `per_lot × lots` is added before min/max."""
    if notional < 0:
        raise SMTError(ErrorCode.INVALID_AMOUNT, "Notional must not be negative")
    with decimal.localcontext() as ctx:
        ctx.prec = _PREC
        pct = _tier_pct(rule.tiers, notional) if rule.tiers else rule.pct
        fee = rule.fixed + rule.per_lot * lots + notional * pct / 100
        if rule.min_fee is not None:
            fee = max(fee, rule.min_fee)
        if rule.max_fee is not None:
            fee = min(fee, rule.max_fee)
        return quantize_money(fee, rule.currency)


def compute_fx_fee(rule: FeeRuleData, converted_amount: Decimal, currency: str) -> Decimal:
    with decimal.localcontext() as ctx:
        ctx.prec = _PREC
        return quantize_money(abs(converted_amount) * rule.fx_pct / 100, currency)
