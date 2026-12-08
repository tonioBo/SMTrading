"""The options' own risk rules (spec opzioni §4, §8), run by `risk.checks` for a `us_option`
order once the quantity, the price, the fee and the valuation are known.

Phases 1-2: long only. A buy opens (limit only, `min_dte ≤ dte ≤ max_dte`, never on the
expiry day, a standard tradable contract, spread within the profile's, premium + fees
within the profile's EUR cap, the portfolio's options after the order within its share of
the equity, paid from available cash, never leverage). A sell only closes: never below
zero («vendita allo scoperto di opzioni non ammessa»).
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.common.money import decimal_to_str
from smtrading.engine.models import OrderSide, OrderType
from smtrading.options.occ import OPTION_MULTIPLIER

NY = ZoneInfo("America/New_York")
SHORT_MESSAGE = "vendita allo scoperto di opzioni non ammessa"


def _rule(rule: str, message: str, limit=None, value=None,
          code: ErrorCode = ErrorCode.OPTION_RULE) -> SMTError:
    details = {"rule": rule}
    if limit is not None:
        details["limit"] = decimal_to_str(limit) if isinstance(limit, Decimal) else str(limit)
    if value is not None:
        details["value"] = decimal_to_str(value) if isinstance(value, Decimal) else str(value)
    return SMTError(code, message, details)


def days_to_expiry(expiry, now: datetime) -> int:
    return (expiry - now.astimezone(NY).date()).days


def spread_pct(bid: Decimal | None, ask: Decimal | None) -> Decimal | None:
    """The spread as a percentage of the mid; None without both sides."""
    if bid is None or ask is None or bid <= 0 or ask < bid:
        return None
    mid = (bid + ask) / 2
    return (ask - bid) / mid * 100


@dataclass(frozen=True)
class OptionOrderFacts:
    """What `risk.checks` knows of the order when it calls `check_option_order` (EUR
    amounts unrounded)."""

    side: OrderSide
    order_type: OrderType
    qty: Decimal  # as requested, before any reduce-only clamp
    before: Decimal  # the position before the order
    limit_price: Decimal | None
    bid: Decimal | None
    ask: Decimal | None
    premium_eur: Decimal  # qty x price
    fees_eur: Decimal  # trade fee + fx fee
    options_value_eur: Decimal  # the portfolio's options now (market value)
    equity_eur: Decimal
    cash_eur: Decimal  # cash only, never leverage
    now: datetime


def check_option_order(profile, contract, facts: OptionOrderFacts) -> None:
    """Raises SMTError (OPTION_RULE, SHORT_NOT_ALLOWED) with Italian messages and details
    {rule, limit, value}; returns when the order passes the options' rules."""
    qty = facts.qty
    if qty <= 0 or qty % OPTION_MULTIPLIER != 0:
        raise _rule("contracts_whole", "le opzioni si negoziano in contratti interi "
                    f"(quantità multipla di {OPTION_MULTIPLIER})", OPTION_MULTIPLIER, qty)
    contracts = int(qty / OPTION_MULTIPLIER)
    max_contracts = profile.options_max_contracts_order
    if contracts > max_contracts:
        raise _rule("max_contracts", f"al massimo {max_contracts} contratti per ordine",
                    max_contracts, contracts)
    if facts.side == OrderSide.sell:
        if facts.before - qty < 0:
            raise _rule("short", SHORT_MESSAGE, code=ErrorCode.SHORT_NOT_ALLOWED)
        return
    # buy to open
    if facts.order_type != OrderType.limit or facts.limit_price is None:
        raise _rule("limit_only", "per aprire un'opzione serve un ordine a limite")
    if contract is None:
        raise _rule("contract", "dati del contratto non disponibili")
    dte = days_to_expiry(contract.expiry, facts.now)
    if dte <= 0:
        raise _rule("expiry_day", "il giorno della scadenza non si aprono opzioni", 1, dte)
    if not profile.options_min_dte <= dte <= profile.options_max_dte:
        raise _rule("dte", f"giorni alla scadenza fuori dai limiti del profilo "
                    f"({profile.options_min_dte}–{profile.options_max_dte})",
                    f"{profile.options_min_dte}-{profile.options_max_dte}", dte)
    if not contract.standard:
        raise _rule("not_standard", "contratto aggiustato (non standard): non si apre")
    if not contract.tradable:
        raise _rule("not_tradable", "contratto non negoziabile presso il broker")
    spread = spread_pct(facts.bid, facts.ask)
    if spread is None:
        raise _rule("no_book", "nessun bid/ask per l'opzione: non si apre")
    if spread > profile.options_max_spread_pct:
        raise _rule("spread", f"spread oltre il {decimal_to_str(profile.options_max_spread_pct)}"
                    " % del profilo", profile.options_max_spread_pct, spread.quantize(Decimal("0.01")))
    cost = facts.premium_eur + facts.fees_eur
    cap = profile.options_max_premium_trade_eur
    if cost > cap:
        raise _rule("max_premium", f"premio e commissioni oltre {decimal_to_str(cap)} € per "
                    "ordine", cap, cost.quantize(Decimal("0.01")))
    after = facts.options_value_eur + facts.premium_eur
    share = after / facts.equity_eur * 100 if facts.equity_eur > 0 else None
    if share is None or share > profile.options_max_pct:
        raise _rule("max_pct", f"le opzioni supererebbero il "
                    f"{decimal_to_str(profile.options_max_pct)} % del patrimonio",
                    profile.options_max_pct, share.quantize(Decimal("0.01")) if share else None)
    if cost > facts.cash_eur:
        raise _rule("cash_only", "premio e commissioni si pagano solo con i contanti "
                    "disponibili (mai a prestito)", facts.cash_eur.quantize(Decimal("0.01")),
                    cost.quantize(Decimal("0.01")),
                    code=ErrorCode.INSUFFICIENT_BUYING_POWER)
