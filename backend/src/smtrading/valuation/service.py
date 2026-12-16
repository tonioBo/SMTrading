"""Mark-to-market valuation of a portfolio: equity, exposure, margin requirements.

Quantities come from the ledger `position` balances (source of truth); `avg_price` from
the `positions` projection. Every amount is converted to EUR with qs.get_fx_rate(ccy, "EUR").
The *_eur totals are display values rounded to cents; risk decisions must use the *_raw
totals or PortfolioValuation.margin_level(), which compare unrounded values.

Ruling R23 (I4): when the batch quote fetch fails, symbols are fetched one by one; a
symbol still without a quote is marked with the last cached quote (marketdata cache,
only when `redis` is given) and flagged `stale` (listed in `stale_symbols`). Only a
symbol without any cached quote raises PROVIDER_UNAVAILABLE, except an option: marked
prudently (`_unquoted_option_mark`) and flagged stale, it blocks only option orders.

A quote the quality guard marked `suspect` (marketdata.quality) is flagged `stale` too and,
when `redis` is given and has one, marked at the symbol's last accepted price instead: a
price jump nobody confirmed never moves the equity, the margin or the daily loss.
"""

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, localcontext
from typing import Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.common.money import quantize_money
from smtrading.engine.quotesource import QuoteSource
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.ledger.models import Account, AccountBalance, AccountKind
from smtrading.marketdata.cache import read_quote
from smtrading.marketdata.quality import MAX_SPREAD, last_accepted
from smtrading.marketdata.types import Quote
from smtrading.portfolios.models import Portfolio
from smtrading.positions.models import Position

log = logging.getLogger(__name__)

EUR = "EUR"
_PREC = 60


@dataclass
class PositionValuation:
    symbol: str
    qty: Decimal
    avg_price: Decimal
    mark: Decimal
    currency: str
    market_value: Decimal  # signed, instrument currency
    market_value_eur: Decimal
    unrealized_pnl: Decimal  # instrument currency
    unrealized_pnl_eur: Decimal
    stale: bool = False  # marked with the last cached quote (Ruling R23)
    # where `mark` comes from: "mercato" (the market data), "etoro" (eToro's own price of
    # the position, `broker_marks`, display only)
    mark_source: str = "mercato"


MarginLevel = Literal["ok", "warning", "maintenance"]


@dataclass
class PortfolioValuation:
    """*_eur fields are display values (cents). Decisions use *_raw or margin_level()."""

    portfolio_id: UUID
    base_currency: str
    cash: dict[str, Decimal]
    collateral: dict[str, Decimal]
    margin_loan: dict[str, Decimal]
    positions: list[PositionValuation]
    equity_eur: Decimal
    cash_eur: Decimal
    exposure_eur: Decimal
    initial_req_eur: Decimal
    maint_req_eur: Decimal
    warn_req_eur: Decimal
    buying_power_eur: Decimal
    ts: datetime
    # Unrounded EUR totals: the values risk decisions must compare.
    equity_raw: Decimal
    exposure_raw: Decimal
    initial_req_raw: Decimal
    maint_req_raw: Decimal
    warn_req_raw: Decimal
    buying_power_raw: Decimal
    stale_symbols: list[str] = field(default_factory=list)
    # (spec opzioni §7) the stale symbols that are options: they block only option orders
    stale_option_symbols: list[str] = field(default_factory=list)
    # the market value of the options held (EUR, unrounded): never collateral
    options_value_raw: Decimal = Decimal(0)

    def margin_level(self) -> MarginLevel:
        if self.exposure_raw == 0:
            return "ok"
        if self.equity_raw < self.maint_req_raw:
            return "maintenance"
        if self.equity_raw < self.warn_req_raw:
            return "warning"
        return "ok"


# a quote whose spread is wider than this share of its mid (after hours, thin books) is not
# a fair mark: its mid can sit far from any real trade (e.g. NVDA bid 145.6 / ask 178.29);
# the quote quality guard counts such quotes as `wide_spread` (one constant for both)
MAX_MARK_SPREAD = MAX_SPREAD


def mark_price(quote: Quote) -> Decimal:
    """Mid when both bid and ask are present and the spread is at most MAX_MARK_SPREAD of
    the mid; with a wider spread the last trade (when there is one); else last; else the one
    side there is (04/12 at the US open a quote with only an ask and no last made the daily
    loss check of MOD fail); PROVIDER_UNAVAILABLE if none."""
    if quote.bid is not None and quote.ask is not None:
        with localcontext() as ctx:
            ctx.prec = _PREC
            mid = (quote.bid + quote.ask) / 2
            wide = (mid <= 0 or quote.bid > quote.ask  # crossed (15/12): no price either
                    or (quote.ask - quote.bid) > mid * MAX_MARK_SPREAD)
        if not wide or quote.last is None:
            return mid
        return quote.last
    if quote.last is not None:
        return quote.last
    side = quote.bid if quote.bid is not None else quote.ask
    if side is not None and side > 0:
        return side
    raise SMTError(
        ErrorCode.PROVIDER_UNAVAILABLE, "quote has no price", {"symbol": quote.symbol}
    )


OPTION_WIDE_SPREAD = Decimal("0.5")  # of the mid: wider, an option is marked at its bid


def option_mark(bid: Decimal | None, ask: Decimal | None, last: Decimal | None,
                intrinsic: Decimal) -> Decimal:
    """A long option's mark (spec opzioni §7): the mid when the spread is at most 50 % of
    it, else the bid (prudent); without a bid the intrinsic value (at least 0); never above
    the ask. The last trade is not used (often missing or from yesterday)."""
    if bid is not None and bid > 0:
        if ask is not None and ask >= bid:
            with localcontext() as ctx:
                ctx.prec = _PREC
                mid = (bid + ask) / 2
                if ask - bid <= mid * OPTION_WIDE_SPREAD:
                    return mid
        return bid
    value = max(intrinsic, Decimal(0))
    if ask is not None and ask < value:
        return ask
    return value


def _unquoted_option_mark(qty: Decimal, avg: Decimal, intrinsic: Decimal) -> Decimal:
    """An option with no quote at all (none cached either): a long at its intrinsic value
    (0 when the underlying's price is unknown too: never more than it surely is worth), a
    short at least at its opening price (never less than it may cost)."""
    value = max(intrinsic, Decimal(0))
    return value if qty > 0 else max(value, avg)


async def _option_intrinsic(session: AsyncSession, qs: QuoteSource, symbol: str) -> Decimal:
    """The intrinsic value of an option from its underlying's price (0 when unknown)."""
    from smtrading.options.greeks import intrinsic
    from smtrading.options.models import OptionContract

    contract = await session.get(OptionContract, symbol)
    if contract is None:
        return Decimal(0)
    try:
        q = (await qs.get_quotes([contract.underlying])).get(contract.underlying)
    except SMTError:
        return Decimal(0)
    if q is None:
        return Decimal(0)
    try:
        spot = mark_price(q)
    except SMTError:
        return Decimal(0)
    return intrinsic(contract.right, contract.strike, spot)


class _Fx:
    """Per-call cache of ccy -> EUR rates."""

    def __init__(self, qs: QuoteSource) -> None:
        self._qs = qs
        self._rates: dict[str, Decimal] = {EUR: Decimal(1)}

    async def to_eur(self, amount: Decimal, ccy: str) -> Decimal:
        if ccy not in self._rates:
            self._rates[ccy] = await self._qs.get_fx_rate(ccy, EUR)
        with localcontext() as ctx:
            ctx.prec = _PREC
            return amount * self._rates[ccy]


def _eur(amount: Decimal) -> Decimal:
    return quantize_money(amount, EUR)


async def _balances(
    session: AsyncSession, portfolio_id: UUID
) -> dict[AccountKind, dict[str, Decimal]]:
    rows = await session.execute(
        select(Account.kind, Account.asset, AccountBalance.balance)
        .join(AccountBalance, AccountBalance.account_id == Account.id)
        .where(Account.portfolio_id == portfolio_id)
    )
    out: dict[AccountKind, dict[str, Decimal]] = {k: {} for k in AccountKind}
    for kind, asset, balance in rows.all():
        out[kind][asset] = balance
    return out


async def _quotes(
    qs: QuoteSource, symbols: list[str], redis, portfolio_id: UUID,
    optional: frozenset[str] | set[str] = frozenset(),
) -> tuple[dict[str, Quote], set[str]]:
    quotes, stale = await _fetch_quotes(qs, symbols, redis, portfolio_id, optional)
    for sym, q in list(quotes.items()):
        if q.suspect is None:
            continue
        stale.add(sym)
        try:
            ref = await last_accepted(redis, sym) if redis is not None else None
        except Exception:
            log.warning("last accepted price of %s unreadable", sym, exc_info=True)
            ref = None
        if ref is not None:
            quotes[sym] = Quote(sym, None, None, ref, q.ts, q.provider, suspect=q.suspect)
        log.warning("portfolio %s: %s quote suspect (%s), marked %s", portfolio_id, sym,
                    q.suspect, "at the last accepted price" if ref is not None else "as is")
    return quotes, stale


async def _fetch_quotes(
    qs: QuoteSource, symbols: list[str], redis, portfolio_id: UUID,
    optional: frozenset[str] | set[str] = frozenset(),
) -> tuple[dict[str, Quote], set[str]]:
    """(quotes, stale symbols): batch, then one by one, then the cache (Ruling R23). An
    `optional` symbol (an option) without any of them is left out of `quotes` and listed
    stale instead of failing the valuation."""
    try:
        return await qs.get_quotes(symbols), set()
    except SMTError:
        pass
    quotes: dict[str, Quote] = {}
    stale: set[str] = set()
    for sym in symbols:
        try:
            quotes.update(await qs.get_quotes([sym]))
            continue
        except SMTError as e:
            error = e
        cached = await read_quote(redis, sym) if redis is not None else None
        if cached is None and sym in optional:
            log.warning("portfolio %s: %s has no quote nor cached quote (%s): marked "
                        "prudently", portfolio_id, sym, error.code)
            stale.add(sym)
            continue
        if cached is None:
            raise SMTError(
                ErrorCode.PROVIDER_UNAVAILABLE, "quote unavailable", {"symbol": sym}
            ) from error
        log.warning("portfolio %s: %s marked with the cached quote of %s (%s)",
                    portfolio_id, sym, cached.ts.isoformat(), error.code)
        quotes[sym] = cached
        stale.add(sym)
    return quotes, stale


async def _option_quote_old(session: AsyncSession, symbol: str, quote: Quote) -> bool:
    """An option quote older than the class threshold (900 s) while its market is open;
    out of session the close's quote is not old (spec opzioni §7)."""
    from smtrading.instruments.market_hours import market_status
    from smtrading.risk.settings import get_stale_threshold

    now = datetime.now(UTC)
    threshold = await get_stale_threshold(session, AssetClass.us_option)
    if (now - quote.ts).total_seconds() <= threshold:
        return False
    market = await session.scalar(select(Instrument.market).where(Instrument.symbol == symbol))
    try:
        return bool(market) and market_status(market, now).is_open
    except Exception:  # noqa: BLE001 - an unknown calendar: not old
        return False


async def held_symbols(session: AsyncSession, portfolio_ids: list[UUID]) -> list[str]:
    """The symbols with a non-zero position balance in any of the portfolios (one query):
    what value_portfolio will quote, so a page valuing many portfolios can fetch them in
    one batch first (MemoQuoteSource.prefetch)."""
    if not portfolio_ids:
        return []
    return sorted(set(await session.scalars(
        select(Account.asset)
        .join(AccountBalance, AccountBalance.account_id == Account.id)
        .where(Account.portfolio_id.in_(portfolio_ids),
               Account.kind == AccountKind.position, AccountBalance.balance != 0)
    )))


async def broker_marks_of(redis, portfolio: Portfolio) -> dict[str, Decimal]:
    """eToro's own fresh prices of the positions of the portfolio's link
    (brokers.etoro_marks), {} for any other portfolio or when there are none."""
    from smtrading.brokers import etoro_marks

    if redis is None or portfolio.broker_link_id is None:
        return {}
    return await etoro_marks.fresh(redis, portfolio.broker_link_id)


def broker_mark(sym: str, market: Decimal, marks: dict[str, Decimal],
                portfolio_id: UUID) -> Decimal | None:
    """The broker's own price of `sym` when there is one near the market mark."""
    from smtrading.brokers import etoro_marks

    rate = marks.get(sym)
    if rate is None:
        return None
    if not etoro_marks.usable(rate, market):
        log.debug("portfolio %s: eToro price %s of %s too far from the market mark %s: "
                  "market mark kept", portfolio_id, rate, sym, market)
        return None
    return rate


async def value_portfolio(
    session: AsyncSession, qs: QuoteSource, portfolio_id: UUID, *, redis=None,
    broker_marks: bool = False,
) -> PortfolioValuation:
    """The portfolio's valuation at market marks. `broker_marks=True` (display callers
    only: the portal's pages, the agents' portfolio and positions reads, the Telegram
    summaries) marks the positions of an eToro-linked portfolio at eToro's own fresh
    price when there is one (brokers.etoro_marks, `mark_source="etoro"`); risk checks,
    orders, snapshots and every other decision keep the default, the market marks."""
    portfolio = await session.get(Portfolio, portfolio_id)
    if portfolio is None:
        raise SMTError(
            ErrorCode.NOT_FOUND, "portfolio not found", {"portfolio_id": str(portfolio_id)}
        )
    balances = await _balances(session, portfolio_id)
    held = {s: q for s, q in balances[AccountKind.position].items() if q != 0}
    symbols = sorted(held)

    currencies: dict[str, str] = {}
    options: set[str] = set()
    avg_prices: dict[str, Decimal] = {}
    quotes: dict[str, Quote] = {}
    stale: set[str] = set()
    if symbols:
        rows = (await session.execute(
            select(Instrument.symbol, Instrument.currency, Instrument.asset_class)
            .where(Instrument.symbol.in_(symbols))
        )).all()
        currencies = {sym: ccy for sym, ccy, _ac in rows}
        options = {sym for sym, _ccy, ac in rows if ac == AssetClass.us_option}
        avg_prices = dict(
            (await session.execute(
                select(Position.symbol, Position.avg_price)
                .where(Position.portfolio_id == portfolio_id, Position.symbol.in_(symbols))
            )).all()
        )
        quotes, stale = await _quotes(qs, symbols, redis, portfolio_id, options)
    own = await broker_marks_of(redis, portfolio) if broker_marks and symbols else {}

    fx = _Fx(qs)
    positions: list[PositionValuation] = []
    for sym in symbols:
        quote = quotes.get(sym)
        if quote is None and sym in options:
            stale.add(sym)  # blocks only option orders (spec opzioni §7)
        elif quote is None:
            raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE, "quote unavailable", {"symbol": sym})
        qty = held[sym]
        ccy = currencies.get(sym)
        if ccy is None:
            raise SMTError(ErrorCode.SYMBOL_NOT_FOUND, "instrument not found", {"symbol": sym})
        avg = avg_prices.get(sym)
        if avg is None:
            log.warning(
                "position %s of portfolio %s has no projection row; avg_price=0",
                sym, portfolio_id,
            )
            avg = Decimal(0)
        if sym in options and quote is None:
            mark = _unquoted_option_mark(qty, avg, await _option_intrinsic(session, qs, sym))
        elif sym in options:
            intrinsic = (await _option_intrinsic(session, qs, sym)
                         if quote.bid is None or quote.bid <= 0 else Decimal(0))
            mark = option_mark(quote.bid, quote.ask, quote.last, intrinsic)
            if await _option_quote_old(session, sym, quote):
                stale.add(sym)
        else:
            mark = mark_price(quote)
        source = "mercato"
        if sym not in options and (rate := broker_mark(sym, mark, own, portfolio_id)):
            mark, source = rate, "etoro"
            stale.discard(sym)  # eToro's price is fresh (etoro_marks.MAX_AGE_S)
        with localcontext() as ctx:
            ctx.prec = _PREC
            mv = qty * mark
            pnl = (mark - avg) * qty
        positions.append(PositionValuation(
            symbol=sym, qty=qty, avg_price=avg, mark=mark, currency=ccy,
            market_value=mv, market_value_eur=await fx.to_eur(mv, ccy),
            unrealized_pnl=pnl, unrealized_pnl_eur=await fx.to_eur(pnl, ccy),
            stale=sym in stale, mark_source=source,
        ))

    cash = balances[AccountKind.cash]
    collateral = balances[AccountKind.collateral]
    margin_loan = balances[AccountKind.margin_loan]
    cash_parts = [await fx.to_eur(amount, ccy) for ccy, amount in cash.items()]
    other_parts = [
        await fx.to_eur(amount, ccy) for ccy, amount in [*collateral.items(), *margin_loan.items()]
    ]

    with localcontext() as ctx:
        ctx.prec = _PREC
        cash_eur = sum(cash_parts, Decimal(0))
        other_eur = sum(other_parts, Decimal(0))
        market_eur = sum((p.market_value_eur for p in positions), Decimal(0))
        exposure = sum((abs(p.market_value_eur) for p in positions), Decimal(0))
        equity = cash_eur + other_eur + market_eur
        lev = portfolio.leverage
        # options (spec opzioni §7-§8): paid in full, never collateral for the leverage
        # (no effect without options, nor at leverage 1)
        opt_mv = sum((p.market_value_eur for p in positions if p.symbol in options), Decimal(0))
        opt_exp = sum((abs(p.market_value_eur) for p in positions if p.symbol in options),
                      Decimal(0))
        initial = (exposure - opt_exp) / lev + opt_exp
        maint = initial * portfolio.maintenance_margin_pct / 100
        warn = initial * portfolio.warning_margin_pct / 100
        buying_power = (equity - opt_mv) * lev - (exposure - opt_exp)

    return PortfolioValuation(
        portfolio_id=portfolio_id, base_currency=portfolio.base_currency,
        cash=cash, collateral=collateral, margin_loan=margin_loan, positions=positions,
        equity_eur=_eur(equity), cash_eur=_eur(cash_eur), exposure_eur=_eur(exposure),
        initial_req_eur=_eur(initial), maint_req_eur=_eur(maint), warn_req_eur=_eur(warn),
        buying_power_eur=_eur(buying_power), ts=datetime.now(UTC),
        equity_raw=equity, exposure_raw=exposure, initial_req_raw=initial,
        maint_req_raw=maint, warn_req_raw=warn, buying_power_raw=buying_power,
        stale_symbols=sorted(stale),
        stale_option_symbols=sorted(stale & options), options_value_raw=opt_mv,
    )
