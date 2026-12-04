"""Settlement of a US cash account (T+1): no buy with money not yet settled.

A real Alpaca account here is a cash account (R8.10). The proceeds of a share sale settle
one business day later (T+1: the next NYSE session that is not a US bank holiday), yet
Alpaca already counts them in the cash and buying power it reports (04/12, REA: 104.98 $
available right after the first sale). Buying with them and selling that buy before they
settle is a good-faith violation (three in twelve months restrict the account for 90
days); paying a buy with the sale of the same shares is free-riding. The minimal rule
that makes both impossible: on such an account a buy is paid with settled cash only, so
every position is fully paid when bought and can be sold at any time.

`unsettled_proceeds` is what a portfolio's own sells (equities: crypto settles at once)
brought in that has not settled yet, net of the fee charged on the fill, in the
portfolio's base currency; `risk.live_checks.check_live_cash` takes it off the cash a
real buy may use (at placement and again at the send) and says until when. Computed
from the portfolio's fills (the time they were booked: a later booking only delays the
settlement date, never brings it forward), never from the broker.
"""

from datetime import date, datetime, timedelta
from decimal import Decimal, localcontext
from functools import lru_cache
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.brokers.models import BrokerLink
from smtrading.engine.models import Fill, OrderSide
from smtrading.engine.quotesource import QuoteSource
from smtrading.instruments.market_hours import session_on
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.portfolios.models import Portfolio

# the real-money kinds whose account settles share sales T+1 (US cash accounts)
T1_SETTLEMENT_KINDS = frozenset({"alpaca_live"})
NEW_YORK = ZoneInfo("America/New_York")
_LOOKBACK = timedelta(days=12)  # longer than any T+1 across holidays and weekends
_PREC = 60


@lru_cache(maxsize=64)
def _bank_holidays(year: int) -> frozenset[date]:
    from pandas.tseries.holiday import USFederalHolidayCalendar

    days = USFederalHolidayCalendar().holidays(f"{year}-01-01", f"{year}-12-31")
    return frozenset(d.date() for d in days)


def settlement_date(trade_date: date) -> date:
    """T+1: the first day after `trade_date` with an NYSE session that is not a US
    federal (bank) holiday (Columbus Day, Veterans Day: exchange open, no settlement)."""
    day = trade_date + timedelta(days=1)
    for _ in range(15):
        if day not in _bank_holidays(day.year) and session_on("NYSE", day) is not None:
            return day
        day += timedelta(days=1)
    return day


def settles_t1(link: BrokerLink | None) -> bool:
    return link is not None and link.kind in T1_SETTLEMENT_KINDS


async def unsettled_proceeds(
    session: AsyncSession, qs: QuoteSource, portfolio: Portfolio, now: datetime,
) -> tuple[Decimal, date | None]:
    """(the portfolio's sale proceeds not settled at `now`, in its base currency; the
    date the last of them settles, None when nothing is pending)."""
    from smtrading.risk.live_checks import to_currency

    today = now.astimezone(NEW_YORK).date()
    rows = (await session.execute(
        select(Fill.qty, Fill.price, Fill.fee_amount, Fill.fee_currency, Fill.created_at,
               Instrument.currency)
        .join(Instrument, Instrument.symbol == Fill.symbol)
        .where(Fill.portfolio_id == portfolio.id, Fill.side == OrderSide.sell,
               Instrument.asset_class != AssetClass.crypto,
               Fill.created_at >= now - _LOOKBACK, Fill.created_at <= now)
    )).all()
    total, last = Decimal(0), None
    for qty, price, fee, fee_ccy, at, ccy in rows:
        settles = settlement_date(at.astimezone(NEW_YORK).date())
        if settles <= today:
            continue
        with localcontext() as ctx:
            ctx.prec = _PREC
            amount = qty * price - (fee if fee and fee_ccy == ccy else Decimal(0))
        total += await to_currency(qs, amount, ccy, portfolio.base_currency)
        last = settles if last is None or settles > last else last
    return max(total, Decimal(0)), last
