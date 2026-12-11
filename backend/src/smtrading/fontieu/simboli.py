"""The European titles of interest and the deterministic linking of a news item to them.

Of interest (spec): `eu_equity` instruments (European shares and ETF/ETC) held on a real-money portfolio, ordered there
in the last ORDERED_DAYS (traded), or in an agent's watchlist (watched). A news item is linked to one when its
headline or summary cites it (`newsllm.rules.cited`: the ticker written as a ticker, the company's name)."""

from datetime import datetime, timedelta

from sqlalchemy import select, union
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.engine.models import Order
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.newsllm import rules
from smtrading.portfolios.models import real_money_portfolio_ids
from smtrading.positions.models import Position
from smtrading.watch.models import WatchlistItem

ORDERED_DAYS = 30
MAX_CANDIDATES = 80


async def interesse(session: AsyncSession, now: datetime) -> dict[str, str]:
    """symbol → name of the European titles of interest, held first, at most MAX_CANDIDATES."""
    real = real_money_portfolio_ids()
    held = select(Position.symbol).where(Position.portfolio_id.in_(real), Position.qty != 0)
    ordered = select(Order.symbol).where(Order.portfolio_id.in_(real),
                                         Order.created_at >= now - timedelta(days=ORDERED_DAYS))
    watched = select(WatchlistItem.symbol)
    syms = union(held, ordered, watched).subquery()
    rows = (await session.execute(
        select(Instrument.symbol, Instrument.name)
        .where(Instrument.symbol.in_(select(syms.c[0])), Instrument.asset_class == AssetClass.eu_equity)
        .order_by(Instrument.symbol))).all()
    held_set = set((await session.scalars(held)).all())
    ordered_rows = sorted(rows, key=lambda r: (r[0] not in held_set, r[0]))
    return {s: n for s, n in ordered_rows[:MAX_CANDIDATES]}


def collega(testo: str, interesse: dict[str, str]) -> list[str]:
    """The titles of interest cited in `testo`, sorted."""
    return sorted(s for s, n in interesse.items() if rules.cited(testo, s, n))
