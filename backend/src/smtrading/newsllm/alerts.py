"""The sentinel on the real-money holdings: after a round, a grave news item on a title held on a real-money portfolio
(REA, RIT: `real_money_portfolio_ids`) reaches Matteo on Telegram (spec «Sentinella»).

A row alerts when: grave (`rules.final_grave`: grave_regola, or grave_modello on a headline that is not an opinion or
valuation piece) AND a verified symbol AND an open position (qty ≠ 0) on a
real-money portfolio AND `published_at` within MAX_AGE (a backfill after a shutdown only fills the archive).
At most one alert per symbol every ALERT_EVERY: the other grave rows of the symbol in that time (the same story told
by several sources) wait (`in_riepilogo`) and are told together, as lines, in one summary message at the next round
(`riepilogato`). The night is silent by the sender's quiet hours, as every other message. Category `live` (a
real-money message: never dropped as stale), origin `gpu` (the river's «Modello locale (GPU)» node).

The position's result is read from the quote cache (no provider call): «risultato non disponibile» without a quote."""

import logging
from collections import defaultdict
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from smtrading.marketdata.cache import read_quote
from smtrading.newsllm import rules
from smtrading.newsllm.models import NewsClassification
from smtrading.portfolios.models import Portfolio, real_money_portfolio_ids
from smtrading.positions.models import Position
from smtrading.storico.dati_models import NewsRow
from smtrading.telegram.outbox import LIVE_CATEGORY, enqueue
from smtrading.telegram.render import utf16_len
from smtrading.valuation.service import mark_price

log = logging.getLogger(__name__)

ALERT_EVERY = timedelta(hours=6)
MAX_AGE = timedelta(hours=24)
SOURCE = "system:gpu"
TITLE_MAX = 300
SUMMARY_TITLE_MAX = 160
SUMMARY_MAX = 3800
FOOTER = "Informazione, non un ordine."

Holding = tuple[str, Decimal, Decimal | None]  # (portfolio, qty, result % or None)


def _qty(q: Decimal) -> str:
    s = format(q.normalize(), "f")
    return s.replace(".", ",")


def _pct(p: Decimal) -> str:
    v = p.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    return f"{'+' if v > 0 else ''}{format(v, 'f').replace('.', ',')}%"


def render_alert(*, symbol: str, title: str, link: str | None, tipo: str | None, motivo: str | None,
                 holdings: list[Holding]) -> str:
    lines = [f"🗞 REALE · notizia grave su {symbol}", title[:TITLE_MAX]]
    for name, qty, pct in holdings:
        lines.append(f"{name}: {_qty(qty)} in posizione, "
                     + (_pct(pct) if pct is not None else "risultato non disponibile"))
    kind = (tipo or "altro").replace("_", " ")
    lines.append(f"Tipo: {kind} · {motivo}" if motivo else f"Tipo: {kind}")
    if link:
        lines.append(link)
    lines.append(FOOTER)
    return "\n".join(lines)


def render_summary(items: list[tuple[str, str]]) -> str:
    """`items`: (symbol, title) of the grave news held back in the last rounds."""
    lines = ["🗞 Altre notizie gravi già segnalate (ultime 6 ore):"]
    size = utf16_len(lines[0])  # Telegram's units (the outbox checks the same)
    for i, (sym, title) in enumerate(items):
        line = f"• {sym}: {title[:SUMMARY_TITLE_MAX]}"
        if size + utf16_len(line) + 1 > SUMMARY_MAX - 60:
            lines.append(f"… e altre {len(items) - i}.")
            break
        lines.append(line)
        size += utf16_len(line) + 1
    lines.append(FOOTER)
    return "\n".join(lines)


async def _holdings(session: AsyncSession, redis: Any, symbol: str) -> list[Holding]:
    rows = (await session.execute(
        select(Portfolio.code, Portfolio.name, Position.qty, Position.avg_price)
        .join(Portfolio, Portfolio.id == Position.portfolio_id)
        .where(Position.symbol == symbol, Position.qty != 0, Position.portfolio_id.in_(real_money_portfolio_ids()))
        .order_by(Portfolio.name))).all()
    if not rows:
        return []
    mark: Decimal | None = None
    try:
        q = await read_quote(redis, symbol) if redis is not None else None
        mark = mark_price(q) if q is not None else None
    except Exception:
        log.debug("news sentinel: no mark for %s", symbol, exc_info=True)
    out: list[Holding] = []
    for code, name, qty, avg in rows:
        pct = None
        if mark is not None and avg:
            pct = (mark - avg) / avg * Decimal(100) * (1 if qty > 0 else -1)
        out.append((code or name, qty, pct))
    return out


async def _send(session: AsyncSession, text: str) -> None:
    await enqueue(session, source=SOURCE, category=LIVE_CATEGORY, level="warning", text=text)


async def _summary(session: AsyncSession) -> int:
    waiting = (await session.execute(
        select(NewsClassification, NewsRow.title).join(NewsRow, NewsRow.id == NewsClassification.news_id)
        .where(NewsClassification.avviso == "in_riepilogo")
        .order_by(NewsRow.published_at, NewsClassification.id))).all()
    if not waiting:
        return 0
    await _send(session, render_summary([(c.simbolo or "?", t) for c, t in waiting]))
    for c, _ in waiting:
        c.avviso = "riepilogato"
    return len(waiting)


async def sentinel_alerts(session: AsyncSession, redis: Any, row_ids: list[int], *,
                          now: datetime) -> dict[str, int]:
    """Sends the waiting summary, then the alerts of the rows `row_ids` (this round's). The caller commits."""
    told_n = await _summary(session)
    sent = 0
    told = aliased(NewsClassification)
    if row_ids:
        cands = (await session.execute(
            select(NewsClassification, NewsRow).join(NewsRow, NewsRow.id == NewsClassification.news_id)
            .where(NewsClassification.id.in_(row_ids), NewsClassification.esito == "ok",
                   NewsClassification.simbolo.is_not(None), NewsClassification.avviso.is_(None),
                   or_(NewsClassification.grave_modello.is_(True), NewsClassification.grave_regola.is_(True)),
                   NewsRow.published_at >= now - MAX_AGE,
                   ~exists().where(told.news_id == NewsClassification.news_id, told.id != NewsClassification.id,
                                   told.avviso.is_not(None)))  # already told under another version
            .order_by(NewsRow.published_at.desc(), NewsClassification.id))).all()
        groups: dict[str, list[tuple[NewsClassification, NewsRow]]] = defaultdict(list)
        for c, n in cands:
            if rules.final_grave(n.title, grave_modello=c.grave_modello, grave_regola=c.grave_regola):
                groups[c.simbolo].append((c, n))
        for symbol, items in groups.items():
            holdings = await _holdings(session, redis, symbol)
            if not holdings:
                continue
            last = await session.scalar(select(func.max(NewsClassification.avvisato_at)).where(
                NewsClassification.simbolo == symbol, NewsClassification.avviso == "inviato"))
            rest = items
            if last is None or now - last >= ALERT_EVERY:
                c, n = items[0]
                await _send(session, render_alert(symbol=symbol, title=n.title, link=n.link, tipo=c.tipo,
                                                  motivo=c.motivo, holdings=holdings))
                c.avviso, c.avvisato_at = "inviato", now
                sent += 1
                rest = items[1:]
            for c, _ in rest:
                c.avviso = "in_riepilogo"
    await session.flush()
    if sent or told_n:
        log.info("news sentinel: %d alert(s), %d news in a summary", sent, told_n)
    return {"avvisi": sent, "riepilogo": told_n}


async def alerts_today(session: AsyncSession, since: datetime) -> int:
    return int(await session.scalar(select(func.count()).select_from(NewsClassification).where(
        NewsClassification.avviso == "inviato", NewsClassification.avvisato_at >= since)) or 0)


__all__ = ["ALERT_EVERY", "MAX_AGE", "alerts_today", "render_alert", "render_summary", "sentinel_alerts"]
