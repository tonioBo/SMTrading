"""pre_trade_check: validation and risk limits run before an order is accepted.

Checks run in a fixed order and stop at the first failure. Business rejections are
returned as CheckResult(ok=False, code, message), never raised. Every risk comparison
uses unrounded values (valuation *_raw fields, Ruling R8).

- `check_quote_age=False` skips the STALE_QUOTE check of market orders (placement while
  the market is closed: the age is checked again at execution).
- `reduce_only` orders (Ruling R22) are clamped to the position at fill, so they never
  increase exposure: they are checked as reducing.
- Ruling R25: with the kill switch on, only orders that strictly reduce the position
  (|after| < |before|, no sign flip; e.g. reduce_only closes) are accepted.
- «Blocco aperture» (risk.halts): while a halt covers the portfolio, the same test
  applies with TRADING_HALTED ("Aperture sospese dal CEO: <reason>"); the kill switch is
  checked first.
- K2 (Matteo 15/12, restricted 16/12): the reduce-only market orders of «Chiudi tutte le
  posizioni reali» and close_position (`close_request`) of a portfolio linked to a broker,
  on every class but the options (`broker_close`; never an option, never another reduce-only market
  order), are priced by the broker: no
  STALE_QUOTE for an old or suspect quote and no PROVIDER_UNAVAILABLE without one; its
  estimate takes the last known price (the quote however old; for a suspect one the last
  accepted price; without one the cached quote, then the position's average price).
- With `redis`, the valuation may mark symbols with cached quotes (Ruling R23); only a
  strictly reducing order is accepted on such a stale valuation.
- A real-money portfolio (linked to a live kind) also runs `risk.live_checks.live_pre_trade`
  (link armed, strict kill switch, no short, cash cap, fuse) once the estimates are known
  and before the risk limits (order notional, position weight, buying power). With
  `live_effects=False` (a preview, a modify) the fuse never trips the portfolio.
- «Piani» (`goals.plans`): a position of an ended piano still being closed (pending,
  closing) cannot grow nor turn to the other side (long 1, sell 3), even when
  |after| <= |before|: RISK_LIMIT_EXCEEDED «posizione in chiusura per fine piano» with
  details {reason: "plan_grace" (a code kept for compatibility), symbol}. A reduce_only
  order is clamped first, so it never flips.
"""

import dataclasses
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, localcontext
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.autorules.ownership import owner_rule
from smtrading.brokers.models import BrokerLink
from smtrading.brokers.registry import exact_step
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.common.money import decimal_to_str, quantize_money
from smtrading.engine.models import OrderSide, OrderType
from smtrading.engine.pricing import fair_view, fill_price, notional_to_qty
from smtrading.engine.quotesource import QuoteSource
from smtrading.fees.calculator import compute_trade_fee, lots_of
from smtrading.fees.resolver import FeeQuote, load_rules, resolve_rule
from smtrading.goals.plans import adds_to, open_closure, plan_closing_error
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.instruments.service import (
    carries,
    floor_to_lot,
    validate_price,
    validate_quantity,
)
from smtrading.intraday.day_trades import day_trade_leverage, fresh_buying_power
from smtrading.intraday.models import day_scope
from smtrading.ledger.models import Account, AccountBalance, AccountKind
from smtrading.marketdata.cache import read_quote
from smtrading.marketdata.quality import SUSPECT_REASON, last_accepted
from smtrading.marketdata.types import Quote
from smtrading.options.risk import OptionOrderFacts, check_option_order
from smtrading.options.switch import options_allowed
from smtrading.portfolios.models import ARCHIVED_MESSAGE, Portfolio, PortfolioStatus
from smtrading.positions.models import Position
from smtrading.risk.halts import covering_halt, halt_message
from smtrading.risk.live_checks import fx_fee_eur, live_link_of, live_pre_trade, to_currency
from smtrading.risk.models import RiskProfile, TradingHalt
from smtrading.risk.profiles import effective_risk_profile
from smtrading.risk.settings import get_default_spread_bps, get_stale_threshold, is_kill_switch_on
from smtrading.valuation.service import PortfolioValuation, mark_price, value_portfolio

EUR = "EUR"
_PREC = 60
# a buy in fractions of a unit (eToro): the broker's minimum position plus 5 % (the price
# may move before the fill); without the broker's figure, 20 USD (15/12/2026)
FRACTIONAL_MIN_MARGIN = Decimal("1.05")
FRACTIONAL_MIN_FALLBACK_USD = Decimal(20)
_LIMIT_TYPES = (OrderType.limit, OrderType.stop_limit)
_STOP_TYPES = (OrderType.stop, OrderType.stop_limit)
OWNED_MESSAGE = ("{symbol} è gestito da una regola automatica attiva su questo portafoglio: "
                 "mettila in pausa prima di operare a mano")
INACTIVE_MESSAGE = ("la regola automatica di {symbol} non è attiva e non ha operazioni "
                    "aperte: l'ordine non può partire")

log = logging.getLogger(__name__)


@dataclass
class CheckResult:
    ok: bool
    code: ErrorCode | None = None
    message: str | None = None
    estimated_price: Decimal | None = None
    estimated_notional_eur: Decimal | None = None
    estimated_fee: FeeQuote | None = None
    estimated_fx_fee_eur: Decimal | None = None
    buying_power_after_eur: Decimal | None = None
    details: dict | None = None


class _Reject(Exception):
    def __init__(self, code: ErrorCode, message: str, details: dict | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details


def _sign(x: Decimal) -> int:
    return (x > 0) - (x < 0)


def _check_whitelist(profile: RiskProfile | None, instrument: Instrument) -> None:
    if profile is None:
        return
    for allowed, value, what in (
        (profile.allowed_symbols, instrument.symbol, "symbol"),
        (profile.allowed_asset_classes, str(instrument.asset_class), "asset class"),
        (profile.allowed_markets, instrument.market, "market"),
    ):
        if allowed and value not in allowed:
            raise _Reject(ErrorCode.SYMBOL_NOT_ALLOWED, f"{what} {value} is not allowed")


def _check_order_shape(
    instrument: Instrument, order_type: OrderType, qty: Decimal | None,
    notional: Decimal | None, limit_price: Decimal | None, stop_price: Decimal | None,
    exact: bool = False, lot: Decimal | None = None,
) -> None:
    """`exact`: the quantity is the whole long position on a broker that carries it
    (`_exact_sell`): valid even when finer than the lot. `lot`: the portfolio's lot
    (`brokers.tradability.broker_lot`), the catalog's when None."""
    if (qty is None) == (notional is None):
        raise _Reject(ErrorCode.INVALID_ORDER, "exactly one of qty and notional is required")
    if qty is not None:
        if not exact:
            validate_quantity(instrument, qty, lot)
    elif not notional > 0:
        raise _Reject(ErrorCode.INVALID_ORDER, "notional must be positive")
    if order_type in _LIMIT_TYPES and limit_price is None:
        raise _Reject(ErrorCode.INVALID_ORDER, f"{order_type} order requires a limit price")
    if order_type in _STOP_TYPES and stop_price is None:
        raise _Reject(ErrorCode.INVALID_ORDER, f"{order_type} order requires a stop price")
    for price in (limit_price, stop_price):
        if price is not None:
            validate_price(instrument, price)


async def _exact_sell(session: AsyncSession, portfolio: Portfolio, instrument: Instrument,
                      side: OrderSide, qty: Decimal | None) -> bool:
    """A sell of exactly the long position, finer than the lot, on a broker that carries
    it exactly (`exact_position_step`, Alpaca equities: a notional buy fills to 9
    decimals, 04/12 REA): the position is sold whole, no residue left behind."""
    if (side != OrderSide.sell or qty is None or portfolio.broker_link_id is None
            or floor_to_lot(qty, instrument.lot_size) == qty):
        return False
    if qty != await _held(session, portfolio.id, instrument.symbol):
        return False
    link = await session.get(BrokerLink, portfolio.broker_link_id)
    return carries(qty, exact_step(link, instrument))


async def _check_fractional_minimum(qs: QuoteSource, blot, ccy: str,
                                    order_notional: Decimal) -> None:
    """A buy in fractions of a unit (`broker_lot`: eToro, EU instruments) is worth at
    least the broker's smallest position (`minPositionExposure`, USD) plus
    FRACTIONAL_MIN_MARGIN for the price moving before the fill; when the broker did not
    say it, FRACTIONAL_MIN_FALLBACK_USD (conservative: the demo answers 10 USD). Whole
    units are not held to it (as before: eToro answers for them)."""
    known = blot.min_exposure_usd
    minimum = (known * FRACTIONAL_MIN_MARGIN if known is not None
               else FRACTIONAL_MIN_FALLBACK_USD)
    with localcontext() as ctx:
        ctx.prec = _PREC
        value_usd = order_notional * await qs.get_fx_rate(ccy, "USD")
    if value_usd < minimum:
        raise _Reject(
            ErrorCode.INVALID_ORDER,
            f"importo sotto il minimo del broker per una quantità frazionaria: almeno "
            f"{minimum.quantize(Decimal('0.01'))} USD (questo ordine ne vale "
            f"{value_usd.quantize(Decimal('0.01'))}); aumenta la quantità o usa unità intere",
            {"reason": "broker_minimum", "min_usd": decimal_to_str(minimum)})


def _kill_switch() -> _Reject:
    return _Reject(ErrorCode.KILL_SWITCH_ACTIVE, "trading is halted by the kill switch")


def _halted(halt: TradingHalt) -> _Reject:
    return _Reject(ErrorCode.TRADING_HALTED, halt_message(halt))


async def _held(session: AsyncSession, portfolio_id, symbol: str) -> Decimal:
    balance = await session.scalar(
        select(AccountBalance.balance)
        .join(Account, Account.id == AccountBalance.account_id)
        .where(
            Account.portfolio_id == portfolio_id, Account.kind == AccountKind.position,
            Account.asset == symbol,
        )
    )
    return balance if balance is not None else Decimal(0)


async def _quote(qs: QuoteSource, symbol: str) -> Quote | None:
    try:
        return (await qs.get_quotes([symbol])).get(symbol)
    except SMTError:
        return None


def _mark_or_none(quote: Quote | None) -> Decimal | None:
    try:
        return mark_price(quote) if quote is not None else None
    except SMTError:  # a quote with no price at all
        return None


async def _last_known_price(session: AsyncSession, redis, portfolio: Portfolio,
                            symbol: str, quote: Quote | None) -> Decimal | None:
    """K2: the price of a broker close without a usable quote: the last accepted price of
    a suspect quote, else the quote's mark; without a quote the cached one (marketdata
    cache), else the position's average price. None when nothing is known."""
    ref = cached = None
    if redis is not None:
        try:
            ref = await last_accepted(redis, symbol) if quote is not None else None
            cached = await read_quote(redis, symbol) if quote is None else None
        except Exception:
            log.warning("last known price of %s unreadable", symbol, exc_info=True)
    price = ref or _mark_or_none(quote) or _mark_or_none(cached)
    if price is not None:
        return price
    avg = await session.scalar(select(Position.avg_price).where(
        Position.portfolio_id == portfolio.id, Position.symbol == symbol))
    return avg or None


# every class but the options (Matteo 16/12: «Chiudi tutto chiude comunque»)
BROKER_CLOSE_ASSETS = frozenset(set(AssetClass) - {AssetClass.us_option})


def broker_close(*, order_type: OrderType, reduce_only: bool, linked: bool,
                 asset_class: AssetClass, close_request: bool) -> bool:
    """K2 (Matteo 15/12, restricted after the revisione 16/12 R1): the quote exemption is
    for the reduce-only market orders of «Chiudi tutte le posizioni reali»
    (flatten_live_portfolio) and close_position (`close_request`) of a broker-linked
    portfolio, on every asset class but the options (stocks, ETFs, crypto, forex): never
    an option (a sell_to_close at market keeps its quote checks), never another
    reduce-only market order."""
    return (close_request and linked and reduce_only and order_type == OrderType.market
            and asset_class in BROKER_CLOSE_ASSETS)


async def _estimate_price(
    session: AsyncSession, qs: QuoteSource, *, portfolio: Portfolio, instrument: Instrument,
    side: OrderSide, order_type: OrderType, limit_price: Decimal | None,
    stop_price: Decimal | None, check_quote_age: bool, broker_close: bool = False,
    redis=None,
) -> tuple[Decimal, Quote | None]:
    """`broker_close` (K2, `broker_close()`): a close of a broker-linked portfolio, priced
    by the broker: the quote's age and the quality guard do not refuse it; a suspect or
    missing quote is replaced by the last known price (`_last_known_price`)."""
    quote = await _quote(qs, instrument.symbol)
    if broker_close and (quote is None or quote.suspect is not None):
        price = await _last_known_price(session, redis, portfolio, instrument.symbol, quote)
        if price is not None:
            return price, quote
    if broker_close:
        check_quote_age = False  # the broker prices it: an old quote is still an estimate
    if order_type == OrderType.market and quote is None:
        raise _Reject(ErrorCode.PROVIDER_UNAVAILABLE, "quote unavailable")
    if order_type == OrderType.market and check_quote_age:
        threshold = await get_stale_threshold(session, instrument.asset_class)
        if (datetime.now(UTC) - quote.ts).total_seconds() > threshold:
            raise _Reject(ErrorCode.STALE_QUOTE, f"quote older than {threshold}s")
        if quote.suspect is not None:  # marketdata.quality: not confirmed by a second source
            raise _Reject(ErrorCode.STALE_QUOTE, "quote not confirmed yet, retry shortly",
                          {"reason": SUSPECT_REASON})
    if order_type in _LIMIT_TYPES:
        return limit_price, quote
    if order_type == OrderType.stop:
        return stop_price, quote
    if quote is None:  # market or trailing stop
        if stop_price is not None:
            return stop_price, None
        raise _Reject(ErrorCode.PROVIDER_UNAVAILABLE, "quote unavailable")
    spread = await get_default_spread_bps(session, instrument.asset_class)
    price = fill_price(
        OrderType.market, side,
        fair_view(quote, synthesize=instrument.asset_class != AssetClass.us_option),
        limit_price=None, slippage_bps=portfolio.slippage_bps,
        default_spread_bps=spread, tick=instrument.tick_size,
    )
    return price, quote


def _check_day_trade_leverage(
    portfolio: Portfolio, link: BrokerLink | None, valuation: PortfolioValuation,
    notional_eur: Decimal, costs: Decimal, increases: bool,
) -> None:
    """Step 9's buying power (equity x leverage - exposure) with the day-trade leverage,
    when it is below the portfolio's (otherwise step 9 already checked the same)."""
    lev = day_trade_leverage(portfolio, link)
    if not increases or lev >= portfolio.leverage:
        return
    with localcontext() as ctx:
        ctx.prec = _PREC
        left = valuation.equity_raw * lev - valuation.exposure_raw - costs - notional_eur
    if left < 0:
        raise _Reject(
            ErrorCode.INSUFFICIENT_BUYING_POWER,
            f"Esposizione oltre la leva ammessa per le operazioni di giornata ({lev}) su "
            "questo portafoglio",
            {"reason": "day_trade_leverage", "leverage": str(lev)},
        )


async def _check_broker_buying_power(
    qs: QuoteSource, portfolio: Portfolio, link: BrokerLink | None, instrument: Instrument,
    order_notional: Decimal, increases: bool, now: datetime,
) -> None:
    """The broker's buying power from a fresh account state (in USD), when exposure grows;
    no fresh state: no refusal."""
    if not increases:
        return
    bp = fresh_buying_power(link, now, crypto=instrument.asset_class == AssetClass.crypto)
    if bp is None:
        return
    ccy = instrument.currency
    rate = Decimal(1) if ccy == "USD" else await qs.get_fx_rate(ccy, "USD")
    with localcontext() as ctx:
        ctx.prec = _PREC
        raw = order_notional * rate
    if raw <= bp:
        return
    usd = quantize_money(raw, "USD")
    read_at = link.pdt_state_at
    at = read_at.astimezone(ZoneInfo(portfolio.timezone)).strftime("%H:%M")
    raise _Reject(
        ErrorCode.INSUFFICIENT_BUYING_POWER,
        f"Importo di {decimal_to_str(usd)} $ oltre il potere d'acquisto del conto "
        f"{link.name} ({decimal_to_str(bp)} $, letto alle {at})",
        {"reason": "broker_buying_power", "notional": decimal_to_str(usd),
         "buying_power": decimal_to_str(bp), "read_at": read_at.isoformat()},
    )


async def _check_option(session: AsyncSession, qs: QuoteSource, profile: RiskProfile | None,
                        instrument: Instrument, valuation: PortfolioValuation,
                        facts: OptionOrderFacts) -> None:
    """The options' own rules (options.risk), with the portfolio's cash in EUR (cash only:
    premium and fees are never paid with leverage)."""
    from types import SimpleNamespace

    from smtrading.options.models import OptionContract
    from smtrading.options.switch import OPTION_PROFILE_DEFAULTS

    cash = Decimal(0)
    for ccy, amount in valuation.cash.items():
        cash += amount * await qs.get_fx_rate(ccy, EUR)
    contract = await session.get(OptionContract, instrument.symbol)
    rules = profile if profile is not None else SimpleNamespace(**OPTION_PROFILE_DEFAULTS)
    try:
        check_option_order(rules, contract, dataclasses.replace(facts, cash_eur=cash))
    except SMTError as e:
        raise _Reject(e.code, e.message, e.details) from None


async def _run(
    session: AsyncSession, qs: QuoteSource, *, portfolio: Portfolio, instrument: Instrument,
    side: OrderSide, qty: Decimal | None, notional: Decimal | None, order_type: OrderType,
    limit_price: Decimal | None, stop_price: Decimal | None, check_quote_age: bool,
    reduce_only: bool, redis, live_flatten: bool = False, now: datetime | None = None,
    live_effects: bool = True, exclude_order=None, day_trade: bool = False,
    auto_rule_id=None,
    close_request: bool = False,
) -> CheckResult:
    # 1-3: switches and whitelist; Ruling R25: with the kill switch on, only orders that
    # strictly reduce the position pass (settled below, once the quantity is known)
    kill_switch = await is_kill_switch_on(session)
    halt = await covering_halt(session, portfolio.id)
    if kill_switch or halt is not None:
        held = await _held(session, portfolio.id, instrument.symbol)
        if held == 0 or (held > 0) == (side == OrderSide.buy):
            raise _kill_switch() if kill_switch else _halted(halt)
    if portfolio.status == PortfolioStatus.archived:
        raise _Reject(ErrorCode.PORTFOLIO_ARCHIVED, ARCHIVED_MESSAGE)
    if portfolio.status == PortfolioStatus.locked:
        raise _Reject(ErrorCode.PORTFOLIO_LOCKED, "portfolio is locked")
    profile = await effective_risk_profile(session, portfolio)
    _check_whitelist(profile, instrument)
    # options (spec opzioni §1): never implied by an empty class list, never admitted by
    # the list alone; with a switch off only a strictly reducing order (sell to close)
    # passes, refused below once the quantity is known
    options_refusal = (await options_allowed(session, portfolio, profile)
                       if instrument.asset_class == AssetClass.us_option else None)

    # 4-5: order shape (in the lot of the portfolio's broker: eToro takes hundredths of
    # the EU instruments it says fractional), then the price estimate
    from smtrading.brokers.tradability import broker_lot

    blot = await broker_lot(session, redis, portfolio, instrument)
    _check_order_shape(instrument, order_type, qty, notional, limit_price, stop_price,
                       exact=await _exact_sell(session, portfolio, instrument, side, qty),
                       lot=blot.lot)
    price, quote = await _estimate_price(
        session, qs, portfolio=portfolio, instrument=instrument, side=side,
        order_type=order_type, limit_price=limit_price, stop_price=stop_price,
        check_quote_age=check_quote_age, redis=redis,
        broker_close=broker_close(
            order_type=order_type, reduce_only=reduce_only,
            linked=portfolio.broker_link_id is not None,
            asset_class=instrument.asset_class, close_request=close_request or live_flatten),
    )
    if qty is None:
        qty = notional_to_qty(notional, price, instrument.lot_size)

    ccy, base = instrument.currency, portfolio.base_currency
    valuation = await value_portfolio(session, qs, portfolio.id, redis=redis)
    before = next(
        (p.qty for p in valuation.positions if p.symbol == instrument.symbol), Decimal(0)
    )
    requested = qty  # before the reduce-only clamp (the options' naked-sell rule)
    with localcontext() as ctx:
        ctx.prec = _PREC
        if reduce_only:  # clamped to the position at fill (Ruling R22)
            qty = min(qty, abs(before))
            against = (before > 0) != (side == OrderSide.buy)
            if before == 0 or not against:
                qty = Decimal(0)
        after = before + qty if side == OrderSide.buy else before - qty
        increases = abs(after) > abs(before)
        reduces = abs(after) < abs(before) and _sign(after) in (0, _sign(before))
    if kill_switch and not reduces:
        raise _kill_switch()
    if halt is not None and not reduces:
        raise _halted(halt)
    if options_refusal is not None and not reduces:
        raise _Reject(ErrorCode.SYMBOL_NOT_ALLOWED, options_refusal,
                      {"reason": "options", "symbol": instrument.symbol})
    # a stale option blocks only the option orders of the portfolio (spec opzioni §7)
    is_option = instrument.asset_class == AssetClass.us_option
    blocking = [s for s in valuation.stale_symbols
                if is_option or s not in valuation.stale_option_symbols]
    if blocking and not reduces:
        raise _Reject(
            ErrorCode.PROVIDER_UNAVAILABLE,
            "valuation uses cached quotes for " + ", ".join(blocking),
        )

    if qty > 0 and adds_to(before, side == OrderSide.buy, qty):  # a flip included
        closing = await open_closure(session, portfolio.id, instrument.symbol)
        if closing is not None:
            e = plan_closing_error(instrument.symbol)
            raise _Reject(e.code, e.message, e.details)

    # 6-7: reduce-only and short permission
    if portfolio.status == PortfolioStatus.reduce_only and not reduces:
        raise _Reject(ErrorCode.REDUCE_ONLY, "portfolio is reduce-only")
    if side == OrderSide.sell and after < 0:
        if profile is not None and not profile.short_allowed:
            raise _Reject(ErrorCode.SHORT_NOT_ALLOWED, "short selling is disabled by the profile")
        if not instrument.shortable:
            raise _Reject(ErrorCode.SHORT_NOT_ALLOWED, f"{instrument.symbol} is not shortable")

    live_link = await live_link_of(session, portfolio)

    # 8a: order notional limit, before the fee and fx lookups
    to_eur = await qs.get_fx_rate(ccy, EUR)
    with localcontext() as ctx:
        ctx.prec = _PREC
        order_notional = quantize_money(qty * price, ccy)
        notional_eur = order_notional * to_eur
    if (blot.fractional and side == OrderSide.buy and qty > 0
            and floor_to_lot(qty, instrument.lot_size) != qty):
        await _check_fractional_minimum(qs, blot, ccy, order_notional)
    max_order = profile.max_order_notional_eur if profile is not None else None
    if max_order is not None and notional_eur > max_order:
        raise _Reject(
            ErrorCode.RISK_LIMIT_EXCEEDED,
            f"order notional exceeds {decimal_to_str(max_order)} EUR",
        )

    # estimates: trade fee, fx fee
    rule = resolve_rule(
        await load_rules(session), portfolio_id=portfolio.id,
        asset_class=instrument.asset_class, side=str(side),
    )
    to_rule_ccy = await qs.get_fx_rate(ccy, rule.currency)
    rule_to_eur = await qs.get_fx_rate(rule.currency, EUR)
    with localcontext() as ctx:
        ctx.prec = _PREC
        fee = compute_trade_fee(rule, order_notional * to_rule_ccy, lots_of(instrument, qty))
        fee_eur = fee * rule_to_eur
    fx_fee = Decimal(0)
    if side == OrderSide.buy:  # the formula the live cash cap uses too
        fx_fee = await fx_fee_eur(qs, rule, base=base, ccy=ccy, notional=order_notional,
                                  fee=fee, cash_in_ccy=valuation.cash.get(ccy, Decimal(0)))
    with localcontext() as ctx:
        ctx.prec = _PREC
        costs = fee_eur + fx_fee
        bp_after = valuation.buying_power_raw - costs
        if increases:
            bp_after -= notional_eur

    if instrument.asset_class == AssetClass.us_option:  # spec opzioni §4, §8
        await _check_option(session, qs, profile, instrument, valuation, OptionOrderFacts(
            side=side, order_type=order_type, qty=requested, before=before,
            limit_price=limit_price, bid=quote.bid if quote is not None else None,
            ask=quote.ask if quote is not None else None, premium_eur=notional_eur,
            fees_eur=costs, options_value_eur=valuation.options_value_raw,
            equity_eur=valuation.equity_raw, cash_eur=Decimal(0), now=now or datetime.now(UTC)))

    if live_link is not None:  # real money: before the position and buying power limits
        est_fees = await to_currency(qs, fee, rule.currency, base) + await to_currency(
            qs, fx_fee, EUR, base)
        await live_pre_trade(
            session, qs, portfolio=portfolio, link=live_link, instrument=instrument,
            side=side, qty=qty, notional=notional,
            est_value=await to_currency(qs, order_notional, ccy, base), est_fees=est_fees,
            reduce_only=reduce_only, live_flatten=live_flatten,
            now=now or datetime.now(UTC), trip=live_effects, exclude_order=exclude_order,
        )

    # 8b: position limit
    if increases and profile is not None and profile.max_position_pct is not None:
        mark = mark_price(quote) if quote is not None else price
        equity = valuation.equity_raw
        with localcontext() as ctx:
            ctx.prec = _PREC
            weight = abs(after) * mark * to_eur / equity * 100 if equity > 0 else None
        if weight is None or weight > profile.max_position_pct:
            raise _Reject(
                ErrorCode.RISK_LIMIT_EXCEEDED,
                f"position would exceed {decimal_to_str(profile.max_position_pct)}% of equity",
            )

    # 9: buying power, only when exposure grows
    if increases and bp_after < 0:
        raise _Reject(ErrorCode.INSUFFICIENT_BUYING_POWER, "insufficient buying power")

    # 10: day trades: the day leverage and the broker's buying power (no cap on the
    # number of day trades since 03/12/2026). Only buys flagged day_trade, or entries of
    # an automatic rule (crypto too), of a portfolio in day_scope; sells are never refused
    if (side == OrderSide.buy and (day_trade or auto_rule_id is not None)
            and day_scope(portfolio)):
        at = now or datetime.now(UTC)
        link = (await session.get(BrokerLink, portfolio.broker_link_id)
                if portfolio.broker_link_id else None)
        _check_day_trade_leverage(portfolio, link, valuation, notional_eur, costs, increases)
        await _check_broker_buying_power(qs, portfolio, link, instrument, order_notional,
                                         increases, at)

    # 11: symbol owned by an automatic rule. Only with the portfolio's switch on (no query
    # otherwise); orders that close are never refused; the rule's own orders pass.
    # Known gap, kept on purpose: with the switch turned off (its rules paused) a trade
    # still open keeps no owner here, since knowing it would cost a query on every order
    # of every portfolio (the live campaign's included); nothing loaded with the order
    # tells a portfolio that once had automatic trades from one that never had
    if portfolio.auto_rules_enabled and not (reduce_only or reduces):
        owner = await owner_rule(session, portfolio.id, instrument.symbol)
        if owner is not None and owner != auto_rule_id:
            raise _Reject(ErrorCode.RISK_LIMIT_EXCEEDED, OWNED_MESSAGE.format(
                symbol=instrument.symbol), {"reason": "auto_rule_owner",
                                            "rule_id": str(owner)})
        if owner is None and auto_rule_id is not None:
            raise _Reject(ErrorCode.RISK_LIMIT_EXCEEDED, INACTIVE_MESSAGE.format(
                symbol=instrument.symbol), {"reason": "auto_rule_inactive",
                                            "rule_id": str(auto_rule_id)})
    elif auto_rule_id is not None and not (reduce_only or reduces):
        # an automatic entry on a portfolio whose switch was turned off: never sent
        raise _Reject(ErrorCode.RISK_LIMIT_EXCEEDED, INACTIVE_MESSAGE.format(
            symbol=instrument.symbol), {"reason": "auto_rule_inactive",
                                        "rule_id": str(auto_rule_id)})

    return CheckResult(
        ok=True, estimated_price=price, estimated_notional_eur=notional_eur,
        estimated_fee=FeeQuote(rule.id, fee, rule.currency),
        estimated_fx_fee_eur=fx_fee, buying_power_after_eur=bp_after,
    )


async def pre_trade_check(
    session: AsyncSession,
    qs: QuoteSource,
    *,
    portfolio: Portfolio,
    instrument: Instrument,
    side: OrderSide,
    qty: Decimal | None,
    notional: Decimal | None,
    order_type: OrderType,
    limit_price: Decimal | None,
    stop_price: Decimal | None,
    check_quote_age: bool = True,
    reduce_only: bool = False,
    redis=None,
    live_flatten: bool = False,
    now: datetime | None = None,
    live_effects: bool = True,
    exclude_order=None,
    day_trade: bool = False,
    auto_rule_id=None,
    close_request: bool = False,
) -> CheckResult:
    try:
        return await _run(
            session, qs, portfolio=portfolio, instrument=instrument, side=side, qty=qty,
            notional=notional, order_type=order_type, limit_price=limit_price,
            stop_price=stop_price, check_quote_age=check_quote_age,
            reduce_only=reduce_only, redis=redis, live_flatten=live_flatten, now=now,
            live_effects=live_effects, exclude_order=exclude_order, day_trade=day_trade,
            auto_rule_id=auto_rule_id, close_request=close_request,
        )
    except _Reject as r:
        return CheckResult(ok=False, code=r.code, message=r.message, details=r.details)
    except SMTError as e:
        return CheckResult(ok=False, code=e.code, message=e.message)
