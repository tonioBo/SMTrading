"""The cost guard of the automatic rules: a rule whose target (take-profit distance,
`target_pct`) is below MIN_TARGET_COST_MULTIPLE times the estimated round-trip cost is
refused when it is created, edited, activated or resumed (never changed silently).

The round-trip cost, in % of the order, is the entry commission plus the exit
commission, each from the fee rule SMTrading resolves for the portfolio, the asset class
and the side (`fees.resolver.resolve_rule`, the same rules the order estimates and the
bookings use):

- the percent part (the tier of the rule's notional; without a notional, the first tier,
  the one of the smallest orders);
- the fixed part, the minimum and the maximum fee, as a share of the rule's amount per
  operation (`notional`, converted into the fee rule's currency). A rule sized in pieces
  (`qty`) has no amount known in advance: only the percent part counts
  (`fixed_included` False, shown in the portal). The same when the exchange rate cannot
  be read.

Not counted: the regulatory fees on sells (Alpaca's SEC/TAF), which SMTrading does not
estimate in advance (they are booked afterwards from the broker's activities,
`brokers.fee_activities`), the currency conversion fee, the spread and the slippage. A
portfolio without an applicable fee rule has no estimate: no guard (its orders are
refused by the risk checks anyway)."""
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal, localcontext
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.fees.calculator import FeeRuleData
from smtrading.fees.resolver import load_rules, resolve_rule
from smtrading.instruments.models import AssetClass

# Owner decision 29/11/2026, from Neurograph's tests: with Alpaca crypto at 0.25% per
# side the default target (+0.5%) never covered the round trip (0.5%). A target must
# leave room for the costs and for the stops on the way: three times the costs, so that
# a win pays at least two losing stops' worth of commissions.
MIN_TARGET_COST_MULTIPLE = Decimal(3)

_PREC = 60
_CENT = Decimal("0.01")

_SAME = object()  # round_trip: the sell side's notional is the buy side's

FxRate = Callable[[str, str], Awaitable[Decimal]]


@dataclass(frozen=True)
class CostEstimate:
    cost_pct: Decimal  # entry + exit, % of the order
    min_target_pct: Decimal  # cost_pct × MIN_TARGET_COST_MULTIPLE
    fixed_included: bool  # False: a fixed/minimum/maximum fee was left out (no amount)


def _has_fixed(rule: FeeRuleData) -> bool:
    return rule.fixed != 0 or rule.min_fee is not None or rule.max_fee is not None


def side_cost_pct(rule: FeeRuleData, notional: Decimal | None) -> Decimal:
    """One side's commission in % of `notional` (in the rule's currency); None: the
    percent part only, of the first tier."""
    with localcontext() as ctx:
        ctx.prec = _PREC
        if notional is None or notional <= 0:
            return rule.tiers[0].pct if rule.tiers else rule.pct
        pct = rule.pct
        if rule.tiers:
            pct = next((t.pct for t in rule.tiers if t.up_to is None or notional <= t.up_to),
                       rule.tiers[-1].pct)
        fee = rule.fixed + notional * pct / 100
        if rule.min_fee is not None:
            fee = max(fee, rule.min_fee)
        if rule.max_fee is not None:
            fee = min(fee, rule.max_fee)
        return fee / notional * 100


def round_trip(buy: FeeRuleData, sell: FeeRuleData, *, notional: Decimal | None,
               sell_notional: Decimal | None | object = _SAME) -> CostEstimate:
    """`notional` in the buy rule's currency (`sell_notional` in the sell rule's, default
    the same); None when the amount (or its rate) is not known."""
    sell_n = notional if sell_notional is _SAME else sell_notional
    assert sell_n is None or isinstance(sell_n, Decimal)
    with localcontext() as ctx:
        ctx.prec = _PREC
        cost = side_cost_pct(buy, notional) + side_cost_pct(sell, sell_n)
        included = not ((notional is None and _has_fixed(buy))
                        or (sell_n is None and _has_fixed(sell)))
        return CostEstimate(cost.normalize() if cost else Decimal(0),
                            (cost * MIN_TARGET_COST_MULTIPLE).normalize() if cost
                            else Decimal(0), included)


def _shown_cost(est: CostEstimate) -> Decimal:
    return est.cost_pct.quantize(_CENT, ROUND_HALF_UP)


def shown_min_target(est: CostEstimate) -> Decimal:
    """The minimum target rounded up to the hundredth: typing it is always accepted."""
    return est.min_target_pct.quantize(_CENT, ROUND_CEILING)


def _it(d: Decimal) -> str:
    if d.as_tuple().exponent > -2:  # type: ignore[operator]
        d = d.quantize(_CENT)
    return format(d, "f").replace(".", ",")


def too_close_message(target_pct: Decimal, est: CostEstimate) -> str:
    return (f"Obiettivo +{_it(target_pct)}% troppo vicino: i costi di andata e ritorno "
            f"stimati sono {_it(_shown_cost(est))}%, serve almeno "
            f"+{_it(shown_min_target(est))}% (tre volte i costi).")


def estimate_dto(est: CostEstimate | None) -> dict:
    """For the portal: the numbers as strings with two decimals (None: no estimate)."""
    if est is None:
        return {"round_trip_cost_pct": None, "min_target_pct": None,
                "multiple": str(MIN_TARGET_COST_MULTIPLE), "fixed_included": None}
    return {"round_trip_cost_pct": str(_shown_cost(est)),
            "min_target_pct": str(shown_min_target(est)),
            "multiple": str(MIN_TARGET_COST_MULTIPLE), "fixed_included": est.fixed_included}


def below_minimum(target_pct: Decimal, est: CostEstimate | None) -> bool:
    return est is not None and target_pct < est.min_target_pct


def check_target(target_pct: Decimal, est: CostEstimate | None, **details) -> None:
    """INVALID_ORDER on `params.target_pct` when the target is below the minimum."""
    if not below_minimum(target_pct, est):
        return
    assert est is not None
    raise SMTError(ErrorCode.INVALID_ORDER, too_close_message(target_pct, est), {
        **details, "field": "params.target_pct", "param": "target_pct",
        **{k: v for k, v in estimate_dto(est).items() if k != "fixed_included"}})


async def _in_currency(notional: Decimal | None, have: str, want: str,
                       fx: FxRate | None) -> Decimal | None:
    if notional is None or have == want:
        return notional
    if fx is None:
        return None
    try:
        rate = await fx(have, want)
    except Exception:  # noqa: BLE001 - no rate: the percent part only
        return None
    return notional * rate


async def estimate(fee_rules: list[FeeRuleData] | tuple[FeeRuleData, FeeRuleData], *,
                   portfolio_id: UUID | None, asset_class: AssetClass,
                   currency: str, notional: Decimal | None,
                   fx: FxRate | None = None) -> CostEstimate | None:
    """The estimate from the fee rules: a (buy, sell) pair as they are, or every rule
    (resolved for the portfolio, the class and each side). `notional` in the instrument's
    `currency`. None when a side has no applicable rule."""
    if isinstance(fee_rules, tuple):
        buy, sell = fee_rules
    else:
        if portfolio_id is None:
            return None
        try:
            buy, sell = (resolve_rule(fee_rules, portfolio_id=portfolio_id,
                                      asset_class=asset_class, side=side)
                         for side in ("buy", "sell"))
        except SMTError as e:
            if e.code == ErrorCode.FEE_RULE_NOT_FOUND:
                return None
            raise
    return round_trip(
        buy, sell, notional=await _in_currency(notional, currency, buy.currency, fx),
        sell_notional=await _in_currency(notional, currency, sell.currency, fx))


async def portfolio_estimate(session: AsyncSession, *, portfolio_id: UUID,
                             asset_class: AssetClass, currency: str,
                             notional: Decimal | None,
                             fx: FxRate | None = None) -> CostEstimate | None:
    return await estimate(await load_rules(session), portfolio_id=portfolio_id,
                          asset_class=asset_class, currency=currency, notional=notional,
                          fx=fx)
