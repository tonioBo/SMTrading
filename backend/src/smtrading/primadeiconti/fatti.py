"""The facts of a «prima dei conti» card, every number copied from a source or computed here (never by the model).

Titles (`titoli`, at most MAX_TITOLI in this order, each once): open positions (at least a lot) on the real-money
portfolios, titles with a resting entry order there (a buy, fillable, not reduce-only, not an OCO leg, role entry or
none: the news sentinel's rule), then the symbols of the agents' watchlists (owner decision of 11/12).

The window (`finestra`): the reports after today up to the next weekday (on Friday: Saturday to Monday).

Per title (`raccogli`): the calendar event (date, hour bmo/amc/dmh, consensus EPS and revenue), the last surprises
(reported EPS against the estimate, from the same calendar call a year back or from `calendar_events`), the news
read by the local model (current version, last NEWS_DAYS days), the documents (SEC filings in `calendar_events` and
use n. 6's cards), and per portfolio the position with its stop and target from the resting protective orders and the
price from the quote cache (no provider call). The positions (`posizioni`) are also computed again when an agent reads
the cards, for its own portfolios only (owner decision of 11/12: each agent sees only its portfolios' stops)."""

import logging
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.engine.models import FILLABLE_STATUSES, Order, OrderSide
from smtrading.instruments.models import Instrument
from smtrading.marketdata.cache import read_quote
from smtrading.newsllm import rules
from smtrading.newsllm.models import NewsClassification
from smtrading.portfolios.models import Portfolio, real_money_portfolio_ids
from smtrading.positions.models import Position, holds_a_lot
from smtrading.primadeiconti.documenti import documenti_recenti
from smtrading.protezione import registro
from smtrading.protezione.guardia import AVVISO
from smtrading.storico.dati_models import CalendarEventRow, NewsRow
from smtrading.valuation.service import mark_price
from smtrading.watch.models import Watchlist, WatchlistItem

log = logging.getLogger(__name__)

NEWS_DAYS = 14
MAX_NEWS = 8
DOC_DAYS = 45
MAX_FILINGS = 5
MAX_SURPRISES = 4
MAX_TITOLI = 60  # the digests' cap (get_digest); the held titles come first, so only watchlist symbols are cut
HISTORY_DAYS = 400
ORE = {"bmo": "prima dell'apertura", "amc": "dopo la chiusura", "dmh": "durante la seduta"}
WATCH_REASON = "ordine d'ingresso aperto"
STOP_TYPES = ("stop", "stop_limit", "trailing_stop")
_TENTH = Decimal("0.1")


def finestra(today: date) -> tuple[date, date]:
    """(first, last) report date a card is prepared for today: tomorrow up to the next weekday."""
    end = today + timedelta(days=1)
    while end.weekday() >= 5:
        end += timedelta(days=1)
    return today + timedelta(days=1), end


def ora_conti(code: Any) -> str | None:
    return ORE.get(str(code).lower()) if code else None


def dec(v: Any) -> Decimal | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        d = Decimal(str(v))
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() else None


def sorpresa_pct(stimato: Decimal, effettivo: Decimal) -> Decimal | None:
    """(actual − estimate) / |estimate| in percent, one decimal; None on a zero estimate."""
    if stimato == 0:
        return None
    return ((effettivo - stimato) / abs(stimato) * 100).quantize(_TENTH, rounding=ROUND_HALF_UP)


def distanza_pct(livello: Decimal | None, prezzo: Decimal | None) -> Decimal | None:
    if livello is None or not prezzo:
        return None
    return ((livello - prezzo) / prezzo * 100).quantize(_TENTH, rounding=ROUND_HALF_UP)


def livelli(orders: list[Any], *, lungo: bool = True) -> tuple[Decimal | None, Decimal | None]:
    """(stop, target) of a position from its resting protective orders: role stop_loss / take_profit first, else a
    stop-type order is a stop and a limit one a target; the tightest of each (closest to the price)."""
    stops: list[Decimal] = []
    targets: list[Decimal] = []
    for o in orders:
        role, kind = getattr(o, "role", None), str(getattr(o, "type", "") or "")
        is_stop = role == "stop_loss" or (role is None and kind in STOP_TYPES)
        is_target = not is_stop and (role == "take_profit" or (role is None and kind == "limit"))
        if is_stop and getattr(o, "stop_price", None) is not None:
            stops.append(o.stop_price)
        elif is_target and getattr(o, "limit_price", None) is not None:
            targets.append(o.limit_price)
    pick_stop, pick_target = (max, min) if lungo else (min, max)
    return (pick_stop(stops) if stops else None, pick_target(targets) if targets else None)


def numero(v: Decimal | None, decimals: int | None = None) -> str | None:
    """Italian decimal comma, no thousands separator («1,52»)."""
    if v is None:
        return None
    if decimals is not None:
        v = v.quantize(Decimal(1).scaleb(-decimals), rounding=ROUND_HALF_UP)
    s = format(v.normalize() if decimals is None else v, "f")
    if "." in s and decimals is None:
        s = s.rstrip("0").rstrip(".")
    return s.replace(".", ",")


def importo(v: Decimal | None) -> str | None:
    """An amount, in miliardi / milioni over a million («94,5 miliardi»)."""
    if v is None:
        return None
    for scale, word in ((Decimal("1e9"), "miliardi"), (Decimal("1e6"), "milioni")):
        if abs(v) >= scale:
            return f"{numero((v / scale).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))} {word}"
    return numero(v)


def pct(v: Any) -> str | None:
    d = dec(v)
    if d is None:
        return None
    return f"{'+' if d > 0 else ''}{numero(d, 1)}%"


# --- the titles --------------------------------------------------------------------------------------------------

async def titoli(session: AsyncSession, redis: Any) -> dict[str, dict[str, list[dict[str, Any]]]]:
    """{symbol: {posizioni: [...], osservazione: [...], liste: [{agent_id, lista}]}}, at most MAX_TITOLI in priority
    order: held on the real-money portfolios, then a resting entry order there, then the agents' watchlists."""
    out: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(
        lambda: {"posizioni": [], "osservazione": [], "liste": []})
    rows = (await session.execute(
        select(Position, Portfolio.code, Portfolio.name)
        .join(Portfolio, Portfolio.id == Position.portfolio_id)
        .where(Position.qty != 0, holds_a_lot(), Position.portfolio_id.in_(real_money_portfolio_ids()))
        .order_by(Position.symbol, Portfolio.name))).all()
    marks: dict[str, Decimal | None] = {}
    for pos, code, name in rows:
        if pos.symbol not in marks:
            marks[pos.symbol] = await _mark(redis, pos.symbol)
        out[pos.symbol]["posizioni"].append(await _position(session, pos, code or name, marks[pos.symbol]))
    entries = (await session.execute(
        select(Order.symbol, Order.portfolio_id, Portfolio.code, Portfolio.name)
        .join(Portfolio, Portfolio.id == Order.portfolio_id)
        .where(Order.portfolio_id.in_(real_money_portfolio_ids()), Order.side == OrderSide.buy,
               Order.status.in_(FILLABLE_STATUSES), Order.reduce_only.is_(False), Order.oco_group_id.is_(None),
               or_(Order.role.is_(None), Order.role == "entry"))
        .distinct().order_by(Order.symbol, Portfolio.name))).all()
    for sym, pid, code, name in entries:
        held = {p["portfolio_id"] for p in out[sym]["posizioni"]} if sym in out else set()
        if str(pid) in held:
            continue
        out[sym]["osservazione"].append({"portfolio_id": str(pid), "portafoglio": code or name,
                                         "motivo": WATCH_REASON})
    for sym, agent_id, lista in await liste(session):
        out[sym]["liste"].append({"agent_id": str(agent_id), "lista": lista})
    return dict(list(out.items())[:MAX_TITOLI])


async def liste(session: AsyncSession, agent_id: Any = None) -> list[tuple[str, Any, str]]:
    """(SYMBOL, agent_id, watchlist name) of the agents' watchlists (one agent's with `agent_id`), by symbol."""
    q = (select(WatchlistItem.symbol, Watchlist.agent_id, Watchlist.name)
         .join(Watchlist, Watchlist.id == WatchlistItem.watchlist_id))
    if agent_id is not None:
        q = q.where(Watchlist.agent_id == agent_id)
    rows = {(sym.strip().upper(), aid, name) for sym, aid, name in (await session.execute(q)).all()
            if sym and sym.strip()}
    return sorted(rows, key=lambda r: (r[0], r[2], str(r[1])))


async def posizioni(session: AsyncSession, redis: Any, symbol: str, portfolios: Any) -> list[dict[str, Any]]:
    """The positions of `symbol` (at least a lot) on the real-money portfolios among `portfolios` (a select of
    portfolio ids), with stop and target: what an agent reads for its own portfolios."""
    rows = (await session.execute(
        select(Position, Portfolio.code, Portfolio.name)
        .join(Portfolio, Portfolio.id == Position.portfolio_id)
        .where(Position.symbol == symbol, Position.qty != 0, holds_a_lot(),
               Position.portfolio_id.in_(real_money_portfolio_ids()), Position.portfolio_id.in_(portfolios))
        .order_by(Portfolio.name))).all()
    if not rows:
        return []
    mark = await _mark(redis, symbol)
    return [await _position(session, pos, code or name, mark) for pos, code, name in rows]


async def _mark(redis: Any, symbol: str) -> Decimal | None:
    if redis is None:
        return None
    try:
        q = await read_quote(redis, symbol)
        return mark_price(q) if q is not None else None
    except Exception:
        log.debug("prima dei conti: no mark for %s", symbol, exc_info=True)
        return None


async def _position(session: AsyncSession, pos: Position, label: str, mark: Decimal | None) -> dict[str, Any]:
    lungo = pos.qty > 0
    orders = (await session.scalars(select(Order).where(
        Order.portfolio_id == pos.portfolio_id, Order.symbol == pos.symbol, Order.status.in_(FILLABLE_STATUSES),
        Order.side == (OrderSide.sell if lungo else OrderSide.buy),
        or_(Order.reduce_only.is_(True), Order.role.in_(("stop_loss", "take_profit")))))).all()
    stop, target = livelli(list(orders), lungo=lungo)
    result = None
    if mark is not None and pos.avg_price:
        result = ((mark - pos.avg_price) / pos.avg_price * 100 * (1 if lungo else -1)).quantize(
            _TENTH, rounding=ROUND_HALF_UP)

    def s(v: Decimal | None) -> str | None:
        return format(v.normalize(), "f") if v is not None else None

    return {"portfolio_id": str(pos.portfolio_id), "portafoglio": label, "qty": s(pos.qty),
            "prezzo_medio": s(pos.avg_price), "prezzo": s(mark), "risultato_pct": s(result),
            "stop": s(stop), "distanza_stop_pct": s(distanza_pct(stop, mark)),
            "obiettivo": s(target), "distanza_obiettivo_pct": s(distanza_pct(target, mark))}


# --- the calendar ------------------------------------------------------------------------------------------------

def prossimi(events: list[Any], start: date, end: date) -> dict[str, Any]:
    """{symbol: its first earnings event in [start, end]}."""
    out: dict[str, Any] = {}
    for e in sorted(events, key=lambda e: e.date):
        if e.kind == "earnings" and start <= e.date <= end and e.symbol not in out:
            out[e.symbol] = e
    return out


def consenso(event: Any) -> dict[str, str] | None:
    data = getattr(event, "data", None) or {}
    out = {k: str(dec(data.get(src))) for k, src in (("eps_stimato", "eps_estimate"),
                                                    ("ricavi_stimati", "revenue_estimate"))
           if dec(data.get(src)) is not None}
    return out or None


def _surprise(d: date, est: Any, act: Any) -> dict[str, Any] | None:
    e, a = dec(est), dec(act)
    if e is None or a is None:
        return None
    sp = sorpresa_pct(e, a)
    return {"data": d.isoformat(), "eps_stimato": str(e), "eps_effettivo": str(a),
            "sorpresa_pct": str(sp) if sp is not None else None}


async def sorprese(session: AsyncSession, symbol: str, events: list[Any], today: date) -> list[dict[str, Any]]:
    """The last MAX_SURPRISES reported quarters, newest first: from the calendar call, else from `calendar_events`."""
    out = []
    for e in sorted((e for e in events if e.symbol == symbol and e.kind == "earnings" and e.date < today),
                    key=lambda e: e.date, reverse=True):
        s = _surprise(e.date, (e.data or {}).get("eps_estimate"), (e.data or {}).get("eps_actual"))
        if s:
            out.append(s)
    if not out:
        rows = (await session.execute(
            select(CalendarEventRow.event_date, CalendarEventRow.forecast, CalendarEventRow.actual)
            .where(CalendarEventRow.kind == "earnings", CalendarEventRow.symbol == symbol,
                   CalendarEventRow.event_date < today, CalendarEventRow.actual.is_not(None),
                   CalendarEventRow.forecast.is_not(None))
            .order_by(CalendarEventRow.event_date.desc()).limit(MAX_SURPRISES * 2))).all()
        seen: set[date] = set()
        for d, fc, ac in rows:
            if d in seen:
                continue
            seen.add(d)
            s = _surprise(d, fc, ac)
            if s:
                out.append(s)
    return out[:MAX_SURPRISES]


# --- news and documents ------------------------------------------------------------------------------------------

async def notizie(session: AsyncSession, symbol: str, version: str, now: datetime) -> list[dict[str, Any]]:
    rows = (await session.execute(
        select(NewsClassification, NewsRow).join(NewsRow, NewsRow.id == NewsClassification.news_id)
        .where(NewsClassification.version == version, NewsClassification.esito == "ok",
               NewsClassification.simbolo == symbol, NewsRow.published_at >= now - timedelta(days=NEWS_DAYS))
        .order_by(NewsRow.published_at.desc(), NewsClassification.id.desc()).limit(MAX_NEWS))).all()
    # a text with possible hidden instructions never reaches the model that writes for the agents
    letture = await registro.oscura(session, [(n, {"motivo": c.motivo}) for c, n in rows])
    nascoste = {n.id for n, _ in letture if n.title == AVVISO}
    return [{"titolo": n.title, "data": n.published_at.date().isoformat(), "tipo": c.tipo, "direzione": c.direzione,
             "grave": rules.final_grave(n.title, grave_modello=c.grave_modello, grave_regola=c.grave_regola),
             "motivo": c.motivo, "link": n.link} for c, n in rows if n.id not in nascoste] + [
            {"titolo": AVVISO, "data": n.published_at.date().isoformat(), "tipo": c.tipo, "direzione": c.direzione,
             "grave": rules.final_grave(n.title, grave_modello=c.grave_modello, grave_regola=c.grave_regola),
             "motivo": None, "link": None} for c, n in rows if n.id in nascoste]


async def documenti(session: AsyncSession, symbol: str, today: date) -> list[dict[str, Any]]:
    """Use n. 6's cards first, then the SEC filings kept in `calendar_events` (form, title, date, link)."""
    out = await documenti_recenti(session, symbol, giorni=DOC_DAYS)
    rows = (await session.execute(
        select(CalendarEventRow).where(CalendarEventRow.kind == "filing", CalendarEventRow.symbol == symbol,
                                       CalendarEventRow.event_date >= today - timedelta(days=DOC_DAYS))
        .order_by(CalendarEventRow.event_date.desc()).limit(MAX_FILINGS))).scalars().all()
    links = {d.get("link") for d in out}
    for r in rows:
        if r.link in links:
            continue
        out.append({"titolo": r.title, "data": r.event_date.isoformat(), "tipo": r.form, "sintesi": None,
                    "link": r.link})
    return out


async def nome(session: AsyncSession, symbol: str) -> str | None:
    return await session.scalar(select(Instrument.name).where(Instrument.symbol == symbol))


async def raccogli(session: AsyncSession, *, symbol: str, event: Any, events: list[Any],
                   titolo: dict[str, list[dict[str, Any]]], version: str, now: datetime) -> dict[str, Any]:
    """The facts of one card (no model)."""
    today = now.date()
    data = getattr(event, "data", None) or {}
    return {"symbol": symbol, "nome": await nome(session, symbol), "data_conti": event.date.isoformat(),
            "ora": ora_conti(data.get("hour")), "consenso": consenso(event),
            "sorprese": await sorprese(session, symbol, events, today),
            "notizie": await notizie(session, symbol, version, now),
            "documenti": await documenti(session, symbol, today),
            "posizioni": titolo.get("posizioni", []), "osservazione": titolo.get("osservazione", []),
            "liste": titolo.get("liste", [])}
