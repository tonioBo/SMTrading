"""«Calendario della settimana» (plan 30): the earnings and ex-dividend dates of the
catalog's index stocks and of the equities held or watched, this week and next (from the cached fundamentals: Yahoo v7 quote),
the instruments held in the active portfolios highlighted, plus the central banks'
meetings.

Macro events: Finnhub's economic calendar is a paid endpoint (403 on the free key,
checked 21/11/2026), so the macro part is a curated static list of the 2026 Fed (FOMC)
and ECB monetary policy meetings from their official calendars, dated MACRO_AS_OF; CPI
and payroll dates are not shown (no free source).
"""

from collections import defaultdict
from datetime import date, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.instruments.models import AssetClass, Instrument
from smtrading.portfolios.models import Portfolio, general_portfolio_ids
from smtrading.positions.models import Position
from smtrading.watch.models import WatchlistItem

MACRO_AS_OF = "2026-11-21"
MACRO_SOURCES = {
    "Fed": "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm",
    "BCE": "https://www.ecb.europa.eu/press/calendars/mgcgc/html/index.it.html",
}
# (decision day, bank, label): the FOMC's second day, the ECB's monetary policy meeting day
MACRO_2026: tuple[tuple[str, str, str], ...] = (
    ("2026-01-28", "Fed", "Riunione FOMC (27-28 gennaio)"),
    ("2026-02-05", "BCE", "Riunione di politica monetaria BCE"),
    ("2026-03-18", "Fed", "Riunione FOMC (17-18 marzo)"),
    ("2026-03-19", "BCE", "Riunione di politica monetaria BCE"),
    ("2026-04-29", "Fed", "Riunione FOMC (28-29 aprile)"),
    ("2026-04-30", "BCE", "Riunione di politica monetaria BCE"),
    ("2026-06-11", "BCE", "Riunione di politica monetaria BCE"),
    ("2026-06-17", "Fed", "Riunione FOMC (16-17 giugno)"),
    ("2026-07-23", "BCE", "Riunione di politica monetaria BCE"),
    ("2026-07-29", "Fed", "Riunione FOMC (28-29 luglio)"),
    ("2026-09-10", "BCE", "Riunione di politica monetaria BCE"),
    ("2026-09-16", "Fed", "Riunione FOMC (15-16 settembre)"),
    ("2026-10-28", "Fed", "Riunione FOMC (27-28 ottobre)"),
    ("2026-10-29", "BCE", "Riunione di politica monetaria BCE"),
    ("2026-12-09", "Fed", "Riunione FOMC (8-9 dicembre)"),
    ("2026-12-17", "BCE", "Riunione di politica monetaria BCE"),
)
EQUITY_CLASSES = (AssetClass.us_equity, AssetClass.eu_equity)


def window(today: date) -> tuple[date, date]:
    """Monday of this week to Sunday of next week."""
    start = today - timedelta(days=today.weekday())
    return start, start + timedelta(days=13)


async def equities(session: AsyncSession) -> list[Instrument]:
    """The active stocks of an index (S&P 500/400/600, Nasdaq-100, the European ones), plus every
    equity or ETF held or in a watchlist: since «Catalogo più grande» (about 4,700 equities) the
    whole catalog would take about 95 Yahoo requests at the first opening of the day."""
    held_or_watched = select(Position.symbol).where(Position.qty != 0).union(
        select(WatchlistItem.symbol))
    return list(await session.scalars(
        select(Instrument).where(Instrument.active.is_(True),
                                 Instrument.asset_class.in_(EQUITY_CLASSES),
                                 or_(func.cardinality(Instrument.indices) > 0,
                                     Instrument.symbol.in_(held_or_watched)))
        .order_by(Instrument.symbol)))


async def held(session: AsyncSession) -> dict[str, list[str]]:
    """symbol -> the general views' portfolios holding it (open position; owner 09/12:
    `general_portfolio_ids`, the real-money ones)."""
    rows = (await session.execute(
        select(Position.symbol, Portfolio.name)
        .join(Portfolio, Portfolio.id == Position.portfolio_id)
        .where(Position.qty != 0, Portfolio.id.in_(general_portfolio_ids()))
        .order_by(Portfolio.name))).all()
    out: dict[str, list[str]] = defaultdict(list)
    for sym, name in rows:
        if name not in out[sym]:
            out[sym].append(name)
    return dict(out)


def assemble(instruments: list[Instrument], figures: dict[str, dict],
             holdings: dict[str, list[str]], today: date) -> dict:
    """The events of the window, by date then held first then symbol."""
    start, end = window(today)
    events: list[dict] = []
    for i in instruments:
        f = figures.get(i.symbol) or {}
        for kind, key in (("earnings", "next_earnings"), ("ex_dividend", "ex_dividend")):
            raw = f.get(key)
            if not raw:
                continue
            d = date.fromisoformat(raw)
            if not start <= d <= end:
                continue
            events.append({
                "date": d.isoformat(), "kind": kind, "symbol": i.symbol, "name": i.name,
                "sector": i.sector, "held": i.symbol in holdings,
                "portfolios": holdings.get(i.symbol, []),
                "estimate": bool(f.get("earnings_estimate")) if kind == "earnings" else False,
                "label": None,
            })
    for day, bank, label in MACRO_2026:
        d = date.fromisoformat(day)
        if start <= d <= end:
            events.append({"date": day, "kind": "macro", "symbol": None, "name": bank,
                           "sector": None, "held": False, "portfolios": [],
                           "estimate": False, "label": label})
    events.sort(key=lambda e: (e["date"], e["kind"] != "macro", not e["held"],
                               e["symbol"] or ""))
    return {
        "from": start.isoformat(), "to": end.isoformat(), "today": today.isoformat(),
        "events": events,
        # covered: a source answered (an empty entry is not knowledge of the dates)
        "covered": sum(1 for i in instruments if (figures.get(i.symbol) or {}).get("source")),
        "total": len(instruments),
        "macro": {"as_of": MACRO_AS_OF, "sources": MACRO_SOURCES,
                  "note": "Riunioni delle banche centrali dai calendari ufficiali 2026; "
                          "CPI e payroll non disponibili (nessuna fonte gratuita)."},
    }
