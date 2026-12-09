"""The Markets page's catalog queries (plan 22): instant search with ranking, the list
filters (sector, index, quick filters), universes for the sector map and the movers, and
the aggregation of day changes into sector tiles and top gainers / losers.

Everything here reads the database only; day changes come from the caller
(`MarketDataRouter.get_day_changes`).
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any

from sqlalchemy import ColumnElement, and_, case, false, func, literal, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.instruments.models import AssetClass, Instrument, InstrumentSource
from smtrading.instruments.taxonomy import INDICES, index_codes_matching
from smtrading.marketsportal.models import MarketScreenRow
from smtrading.portfolios.models import general_portfolio_ids
from smtrading.positions.models import Position
from smtrading.watch.models import WatchlistItem

MAX_SEARCH = 50
RECENT_DAYS = 7
MOVERS = 10
TILE_MEMBERS = 60  # the members a sector tile lists (a large universe stays a light answer)
UNSECTORED = "Senza settore"
# universes of the sector map / movers: the whole catalog, the index codes, all crypto,
# and «mine» (the open positions plus the agents' watchlists)
UNIVERSES: dict[str, str] = {"ALL": "Tutto il catalogo", **INDICES, "CRYPTO": "Crypto",
                             "MINE": "Watchlist e posizioni"}
QUICK_FILTERS = ("portfolio", "watchlist", "favorites", "followed", "strategy", "signal",
                 "recent")
# the average value traded a day over the last 20 sessions (last close × average volume,
# in the instrument's currency: an estimate), from the precomputed daily-bar rows
TURNOVER = MarketScreenRow.close * func.nullif(MarketScreenRow.avg_volume20, 0)
# liquidity bands of the list filter: code -> (label, lower bound, upper bound) of TURNOVER
LIQUIDITY: dict[str, tuple[str, Decimal | None, Decimal | None]] = {
    "high": ("Alta (oltre 100 milioni al giorno)", Decimal(100_000_000), None),
    "mid": ("Media (10–100 milioni)", Decimal(10_000_000), Decimal(100_000_000)),
    "low": ("Bassa (sotto 10 milioni)", None, Decimal(10_000_000)),
    "none": ("Non disponibile", None, None),
}
SORTS: dict[str, Any] = {
    "symbol": Instrument.symbol, "name": Instrument.name, "sector": Instrument.sector,
    "market": Instrument.market, "asset_class": Instrument.asset_class,
    "created_at": Instrument.created_at,
    # from the daily-bar rows (the last close): instruments without one come last
    "liquidity": TURNOVER, "change": MarketScreenRow.chg_1d, "chg_1w": MarketScreenRow.chg_1w,
    "chg_1m": MarketScreenRow.chg_1m, "chg_ytd": MarketScreenRow.chg_ytd,
    "close": MarketScreenRow.close,
}
# the country of an exchange (the list's «Paese» filter); crypto and forex have none
MARKET_COUNTRY: dict[str, str] = {
    "NASDAQ": "US", "NYSE": "US", "NYSEARCA": "US", "NYSE_ARCA": "US", "AMEX": "US",
    "BATS": "US", "MTA": "IT", "XETRA": "DE", "FRANKFURT": "DE", "EURONEXT_PARIS": "FR",
    "EURONEXT_AMSTERDAM": "NL", "EURONEXT_BRUSSELS": "BE", "EURONEXT_LISBON": "PT",
    "EURONEXT_DUBLIN": "IE", "LSE": "GB", "SIX": "CH", "BME": "ES", "OMX_STOCKHOLM": "SE",
    "OMX_HELSINKI": "FI", "OMX_COPENHAGEN": "DK", "OSLO": "NO", "VIENNA": "AT",
}
COUNTRY_LABELS: dict[str, str] = {
    "US": "Stati Uniti", "IT": "Italia", "DE": "Germania", "FR": "Francia",
    "NL": "Paesi Bassi", "BE": "Belgio", "PT": "Portogallo", "IE": "Irlanda",
    "GB": "Regno Unito", "CH": "Svizzera", "ES": "Spagna", "SE": "Svezia", "FI": "Finlandia",
    "DK": "Danimarca", "NO": "Norvegia", "AT": "Austria",
}


def country_markets(country: str) -> list[str]:
    return [m for m, c in MARKET_COUNTRY.items() if c == country]


def liquidity_condition(band: str) -> ColumnElement:
    """The list filter of a LIQUIDITY band (the query joins the daily-bar rows)."""
    if band == "none":
        return TURNOVER.is_(None)
    _, low, high = LIQUIDITY[band]
    conds = [TURNOVER.is_not(None)]
    if low is not None:
        conds.append(TURNOVER >= low)
    if high is not None:
        conds.append(TURNOVER < high)
    return and_(*conds)


def liquidity_band(turnover: Decimal | None) -> str:
    if turnover is None:
        return "none"
    for code, (_, low, high) in LIQUIDITY.items():
        if code != "none" and (low is None or turnover >= low) and (high is None or turnover < high):
            return code
    return "none"


def metrics_dto(r: MarketScreenRow | None) -> dict | None:
    """A list row's figures at the last close (None: not computed yet)."""
    if r is None:
        return None
    turnover = r.close * r.avg_volume20 if r.avg_volume20 else None
    return {"as_of": r.as_of, "close": r.close, "chg_1d": r.chg_1d, "chg_1w": r.chg_1w,
            "chg_1m": r.chg_1m, "chg_ytd": r.chg_ytd, "volume": r.volume,
            "turnover": turnover.quantize(Decimal(1)) if turnover is not None else None,
            "liquidity": liquidity_band(turnover)}


def escape_like(s: str) -> str:
    return re.sub(r"([\\%_])", r"\\\1", s)


def _compact(col: Any) -> Any:
    """The symbol without separators: "brkb" finds BRK-B, "eurusd" EURUSD."""
    return func.replace(func.replace(func.replace(col, "-", ""), ".", ""), "/", "")


# ------------------------------------------------------------------ instant search


def _score(q: str) -> tuple[ColumnElement, ColumnElement]:
    """(score, where) for a search: exact symbol 100, symbol without separators 95,
    symbol prefix 90, name prefix 80, a name word prefix 70, symbol contains 50, name
    contains 40, index 30, sector 25, industry 20."""
    e = escape_like(q)
    compact = re.sub(r"[-./\s]", "", q)
    codes = index_codes_matching(q)
    sym, name = Instrument.symbol, Instrument.name
    whens: list[tuple[ColumnElement, int]] = [
        (func.upper(sym) == q.upper(), 100),
    ]
    if compact:
        whens.append((func.upper(_compact(sym)) == compact.upper(), 95))
    whens += [
        (sym.ilike(f"{e}%", escape="\\"), 90),
        (name.ilike(f"{e}%", escape="\\"), 80),
        (name.ilike(f"% {e}%", escape="\\"), 70),
        (sym.ilike(f"%{e}%", escape="\\"), 50),
        (name.ilike(f"%{e}%", escape="\\"), 40),
    ]
    if codes:
        whens.append((Instrument.indices.overlap(codes), 30))
    whens += [
        (Instrument.sector.ilike(f"%{e}%", escape="\\"), 25),
        (Instrument.industry.ilike(f"%{e}%", escape="\\"), 20),
    ]
    score = case(*whens, else_=literal(0))
    return score, score > 0


def match_field(i: Instrument, q: str) -> str:
    """Which field a hit matched (the UI highlights it)."""
    ql = q.lower()
    compact = re.sub(r"[-./\s]", "", ql)
    sym = i.symbol.lower()
    if ql in sym or (compact and compact == re.sub(r"[-./]", "", sym)):
        return "symbol"
    if ql in i.name.lower():
        return "name"
    if set(index_codes_matching(q)) & set(i.indices or []):
        return "index"
    if i.sector and ql in i.sector.lower():
        return "sector"
    if i.industry and ql in i.industry.lower():
        return "industry"
    return "symbol"


async def search(session: AsyncSession, q: str, limit: int) -> list[tuple[Instrument, int]]:
    """Catalog hits for `q`, best first (active before inactive, shorter symbols first)."""
    q = q.strip()
    if not q:
        return []
    score, where = _score(q)
    rows = await session.execute(
        select(Instrument, score.label("score"))
        .where(where)
        .order_by(score.desc(), Instrument.active.desc(), func.length(Instrument.symbol),
                  Instrument.symbol)
        .limit(min(max(limit, 1), MAX_SEARCH))
    )
    return [(i, int(s)) for i, s in rows.all()]


# ------------------------------------------------------------------ quick filters


async def held_symbols(session: AsyncSession) -> set[str]:
    """Symbols with an open position in a general views' portfolio (owner 09/12:
    `general_portfolio_ids`, the real-money ones)."""
    return set(await session.scalars(
        select(Position.symbol).where(Position.qty != 0,
                                      Position.portfolio_id.in_(general_portfolio_ids()))
        .distinct()))


async def watchlist_symbols(session: AsyncSession) -> set[str]:
    return set(await session.scalars(select(WatchlistItem.symbol).distinct()))


async def strategy_symbols(session: AsyncSession) -> set[str]:
    from smtrading.signals.service import approved_strategies

    return {s for a in await approved_strategies(session) for s in a.symbols}


def signal_symbols(signals: dict | None) -> set[str]:
    """Symbols whose entry rule fires now in the «Segnali» answer (flat and without a
    resting entry: a new signal, as the Signals page counts it)."""
    out: set[str] = set()
    for p in (signals or {}).get("portfolios") or []:
        for s in p.get("strategies") or []:
            for row in s.get("symbols") or []:
                if row.get("triggered_now") and not row.get("position") \
                        and not row.get("open_entry"):
                    out.add(row["symbol"])
    return out


def recent_condition(now: datetime | None = None) -> ColumnElement:
    since = (now or datetime.now(UTC)) - timedelta(days=RECENT_DAYS)
    return or_(Instrument.created_at >= since, Instrument.source == InstrumentSource.auto)


# ------------------------------------------------------------------ universes


async def universe_condition(session: AsyncSession, universe: str) -> ColumnElement:
    """The catalog condition of a universe (UNIVERSES): its active instruments."""
    if universe == "ALL":
        cond: ColumnElement = true()
    elif universe in INDICES:
        cond = Instrument.indices.contains([universe])
    elif universe == "CRYPTO":
        cond = Instrument.asset_class == AssetClass.crypto
    elif universe == "MINE":
        syms = await held_symbols(session) | await watchlist_symbols(session)
        cond = Instrument.symbol.in_(sorted(syms)) if syms else false()
    else:
        raise ValueError(universe)
    return and_(Instrument.active.is_(True), cond)


async def universe_instruments(session: AsyncSession, universe: str) -> list[Instrument]:
    """The active instruments of a universe (UNIVERSES), by symbol."""
    cond = await universe_condition(session, universe)
    return list(await session.scalars(select(Instrument).where(cond).order_by(Instrument.symbol)))


# ------------------------------------------------------------------ aggregation


@dataclass(frozen=True)
class Member:
    symbol: str
    name: str
    sector: str
    currency: str
    last: Decimal
    change_pct: Decimal


def _pct(d: Decimal) -> Decimal:
    return d.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)


def pct2(d: Any) -> Decimal:
    """A change in percent to two places (a float or a Decimal)."""
    return _pct(d if isinstance(d, Decimal) else Decimal(str(d)))


def members(instruments: Iterable[Instrument], changes: dict[str, Any]) -> list[Member]:
    """The instruments with a day change (`changes`: symbol -> DayChange)."""
    out = []
    for i in instruments:
        dc = changes.get(i.symbol)
        if dc is None:
            continue
        out.append(Member(i.symbol, i.name, i.sector or UNSECTORED, i.currency, dc.last,
                          _pct(dc.change_pct)))
    return out


def sector_tiles(rows: list[Member], max_members: int = TILE_MEMBERS) -> list[dict]:
    """One tile per sector: the simple average day change of its members, how many rose
    and fell, the members by change (best first; a sector of more than `max_members`
    lists its best and worst halves only: the count and the average cover all). Tiles by
    member count, then name."""
    groups: dict[str, list[Member]] = {}
    for m in rows:
        groups.setdefault(m.sector, []).append(m)
    tiles = []
    for sector, ms in groups.items():
        avg = sum((m.change_pct for m in ms), Decimal(0)) / len(ms)
        tiles.append({
            "sector": sector, "count": len(ms), "avg_change_pct": _pct(avg),
            "up": sum(m.change_pct > 0 for m in ms), "down": sum(m.change_pct < 0 for m in ms),
            "members": [_member_dto(m) for m in _ends(
                sorted(ms, key=lambda m: (-m.change_pct, m.symbol)), max_members)],
        })
    tiles.sort(key=lambda t: (-t["count"], t["sector"]))
    return tiles


def _ends(ms: list[Member], n: int) -> list[Member]:
    if len(ms) <= n:
        return ms
    return ms[:n - n // 2] + ms[len(ms) - n // 2:]


def movers(rows: list[Member], n: int = MOVERS) -> tuple[list[dict], list[dict]]:
    """(top gainers, top losers): the n best rising and n worst falling, ties by symbol."""
    up = sorted((m for m in rows if m.change_pct > 0), key=lambda m: (-m.change_pct, m.symbol))
    down = sorted((m for m in rows if m.change_pct < 0), key=lambda m: (m.change_pct, m.symbol))
    return [_member_dto(m) for m in up[:n]], [_member_dto(m) for m in down[:n]]


def _member_dto(m: Member) -> dict:
    return {"symbol": m.symbol, "name": m.name, "sector": m.sector, "currency": m.currency,
            "last": m.last, "change_pct": m.change_pct}
