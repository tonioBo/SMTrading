"""Reads of «umore dei social» (no source called): the titles that matter, the ones held on a real-money portfolio,
and a symbol's mood day by day for `get_social_mood`.

The titles that matter (`symbols_that_matter`): `brokers.tradability.relevant_symbols` over every portfolio not
archived (approved strategies, the agents' watchlists, positions, open orders), the ones held on a real-money
portfolio first, at most MAX_SYMBOLS."""

from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.connectors.models import Connector
from smtrading.instruments.service import canonical_symbol
from smtrading.portfolios.models import Portfolio, PortfolioStatus, real_money_portfolio_ids
from smtrading.positions.models import Position
from smtrading.umore import aggregate
from smtrading.umore.fonti import SOURCES
from smtrading.umore.models import SocialPost

ROME = ZoneInfo("Europe/Rome")
MAX_SYMBOLS = 40
MAX_DAYS = 30
LAST_POSTS = 10
# the Plancia's tile (owner 12/12): Bluesky only, never Reddit
DASHBOARD_SOURCE = "social_bluesky"
DASHBOARD_SOURCE_LABEL = "Bluesky"
DASHBOARD_TITLES = 8
NOTE = ("Umore dei social letto dal modello locale su post pubblici (Bluesky, Reddit quando accesi): contesto, mai un "
        "segnale d'ordine. I social sono rumorosi, con bot e tentativi di pump; gli estratti non sono fatti. "
        "picco_menzioni / tono_crollato: controlla notizie e prezzo. Liste vuote: il lavoro è spento o non ha letto "
        "nulla, non «nessuno ne parla».")


def day_of(t: datetime) -> date:
    return t.astimezone(ROME).date()


async def real_held(session: AsyncSession) -> set[str]:
    rows = await session.scalars(select(Position.symbol).where(
        Position.qty != 0, Position.portfolio_id.in_(real_money_portfolio_ids())))
    return {canonical_symbol(s) for s in rows}


def rotate(symbols: list[str], held: set[str], offset: int) -> list[str]:
    """The real-money holdings first (always), then the others starting at `offset` (a round's request budget
    reaches the later ones in the next rounds)."""
    first = [s for s in symbols if s in held]
    rest = [s for s in symbols if s not in held]
    if not rest:
        return first
    k = offset % len(rest)
    return first + rest[k:] + rest[:k]


async def symbols_that_matter(session: AsyncSession) -> list[str]:
    from smtrading.brokers.tradability import relevant_symbols

    ids = list(await session.scalars(select(Portfolio.id).where(Portfolio.status != PortfolioStatus.archived)))
    syms = await relevant_symbols(session, ids)
    held = await real_held(session)
    ordered = [s for s in syms if s in held] + [s for s in syms if s not in held]
    return ordered[:MAX_SYMBOLS]


async def sources_on(session: AsyncSession) -> list[str]:
    return list(await session.scalars(select(Connector.name).where(
        Connector.name.in_(list(SOURCES)), Connector.enabled.is_(True)).order_by(Connector.name)))


async def letture(session: AsyncSession, symbol: str, start: date, end: date) -> list[aggregate.Lettura]:
    """The model's readings of `symbol` from BASELINE_DAYS before `start` to `end` (Rome days)."""
    since = datetime.combine(start - timedelta(days=aggregate.BASELINE_DAYS + 1), datetime.min.time(), tzinfo=UTC)
    until = datetime.combine(end + timedelta(days=2), datetime.min.time(), tzinfo=UTC)
    rows = (await session.execute(select(SocialPost.postato_at, SocialPost.tono, SocialPost.voce, SocialPost.spam)
                                  .where(SocialPost.simbolo == symbol, SocialPost.esito == "ok",
                                         SocialPost.postato_at >= since, SocialPost.postato_at < until))).all()
    return [aggregate.Lettura(giorno=day_of(at), tono=int(t), voce=bool(v), spam=bool(sp)) for at, t, v, sp in rows
            if t is not None]


async def day_signals(session: AsyncSession, symbol: str, today: date) -> list[str]:
    return aggregate.giorni(await letture(session, symbol, today, today), start=today, end=today)[0]["segnali"]


async def mood(session: AsyncSession, symbol: str, *, days: int, now: datetime) -> dict[str, Any]:
    sym = canonical_symbol(symbol)
    end = day_of(now)
    start = end - timedelta(days=max(1, min(days, MAX_DAYS)) - 1)
    giorni = aggregate.giorni(await letture(session, sym, start, end), start=start, end=end)
    last = (await session.execute(
        select(SocialPost).where(SocialPost.simbolo == sym, SocialPost.esito == "ok",
                                 SocialPost.spam.is_(False))
        .order_by(SocialPost.postato_at.desc(), SocialPost.id.desc()).limit(LAST_POSTS))).scalars().all()
    return {"symbol": sym, "giorni": giorni,
            "ultimi_post": [{"fonte": p.fonte, "ora": p.postato_at.isoformat(), "estratto": p.estratto,
                             "tono": p.tono, "argomento": p.argomento, "voce": p.voce} for p in last],
            "fonti_accese": await sources_on(session), "nota": NOTE}


async def riepilogo(session: AsyncSession, now: datetime) -> dict[str, Any]:
    """The Plancia's summary of today (Rome), Bluesky only (owner 12/12: never Reddit): {fonte, acceso (its connector
    is on), oggi: {raccolti (posts collected today), letti (read by the model today, ok)}, titoli
    (`aggregate.titoli_oggi`: the titles talked about today, the alerts on the real-money holdings first)}."""
    today = day_of(now)
    midnight = datetime.combine(today, time(0), tzinfo=ROME).astimezone(UTC)
    since = datetime.combine(today - timedelta(days=aggregate.BASELINE_DAYS + 1), time(0), tzinfo=UTC)
    src = SocialPost.fonte == DASHBOARD_SOURCE
    rows = (await session.execute(select(SocialPost.simbolo, SocialPost.postato_at, SocialPost.tono, SocialPost.voce,
                                         SocialPost.spam)
                                  .where(src, SocialPost.esito == "ok", SocialPost.tono.is_not(None),
                                         SocialPost.postato_at >= since))).all()
    by_symbol: dict[str, list[aggregate.Lettura]] = {}
    for sym, at, tono, voce, spam in rows:
        by_symbol.setdefault(sym, []).append(
            aggregate.Lettura(giorno=day_of(at), tono=int(tono), voce=bool(voce), spam=bool(spam)))
    raccolti = await session.scalar(select(func.count()).select_from(SocialPost)
                                    .where(src, SocialPost.letto_at >= midnight))
    letti = await session.scalar(select(func.count()).select_from(SocialPost)
                                 .where(src, SocialPost.esito == "ok", SocialPost.valutato_at >= midnight))
    acceso = await session.scalar(select(Connector.enabled).where(Connector.name == DASHBOARD_SOURCE))
    return {"fonte": DASHBOARD_SOURCE_LABEL, "acceso": bool(acceso),
            "oggi": {"raccolti": int(raccolti or 0), "letti": int(letti or 0)},
            "titoli": aggregate.titoli_oggi(by_symbol, held=await real_held(session), today=today,
                                            limit=DASHBOARD_TITLES)}
