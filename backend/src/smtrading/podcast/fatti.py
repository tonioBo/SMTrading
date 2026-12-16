"""The facts of an edition, read from SMTrading (read only: nothing here places, changes or cancels an order), for
the real-money accounts only (`real_money_portfolio_ids`):

- `indici`: the day move of the edition's index ETFs (`router.get_day_changes`; left out when missing);
- `conti`: the day P&L of the edition's real accounts (`Edizione.conti`, by broker kind), as the dashboard computes
  it (`day_pnl_detail`: equity − today's day_open − net deposits);
- `posizioni`: the open positions on the edition's markets, P&L and tightest active stop (as the Telegram summary);
- `operazioni`: today's fills (Rome date) on the edition's markets; `ordini_aperti`: the entry orders still waiting;
- `segnali`: the «Segnali» page's payload (`cached_body_within`: the cache, computed like the page when cold, at
  most SIGNALS_WAIT_S), the entries triggered now or at the last close on the real-money portfolios (`segnali_scattati`);
- `decisioni`: today's decisions of the agents on the real accounts or general (as the 18:00 summary);
- `notizie`: the local model's reading of the news published since the last morning: the ones about our titles
  (held or in watch) first, then the graves, then by importance; filtered on the edition's markets.

Every part is best effort: a part that cannot be read is left empty, named in `mancanti` and logged."""

import logging
import re
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.activity.models import Decision
from smtrading.admin.routes_signals import cached_body_within, cached_signals
from smtrading.brokers.models import BrokerLink
from smtrading.engine.models import OPEN_STATUSES, Fill, Order
from smtrading.instruments.models import Instrument
from smtrading.newsllm.models import NewsClassification, NewsFactMember
from smtrading.podcast import parole
from smtrading.podcast.copione import (
    Conto,
    Decisione,
    Fatti,
    Indice,
    Notizia,
    Operazione,
    Posizione,
    Segnale,
)
from smtrading.podcast.edizioni import EUROPA_SUFFISSI, Edizione
from smtrading.podcast.parole import CONTI_PARLATI
from smtrading.portfolios.models import Portfolio, real_money_portfolio_ids
from smtrading.portfolios.queries import day_pnl_detail
from smtrading.positions.models import Position
from smtrading.positions.open_view import STOP_TYPES
from smtrading.storico.dati_models import NewsRow
from smtrading.telegram.details import _stops
from smtrading.valuation.service import value_portfolio

log = logging.getLogger(__name__)

ROME = ZoneInfo("Europe/Rome")
SIGNALS_WAIT_S = 90.0
MAX_NOTIZIE = 6
NEWS_FROM = time(6, 0)  # news published since 06:00 Rome of the day
_NEWS_SCAN = 400


def _dec(v: Any) -> Decimal | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        d = Decimal(str(v))
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() else None


def _plain(text: str | None, limit: int = 160) -> str:
    t = " ".join((text or "").split())
    return t if len(t) <= limit else t[:limit].rsplit(" ", 1)[0]


def _account_name(p: Portfolio) -> str:
    return " ".join(p.name.split())


def news_market_ok(ed: Edizione, simbolo: str | None, tipo: str | None, mercato: str | None) -> bool:
    """A news item belongs to the edition when its verified symbol trades on the edition's markets; one without a
    symbol only when it is about the macro or the market in general (told in both editions). A symbol not in the
    catalog goes by its Yahoo suffix: a European one (.MI, .DE, .PA…) to Europa, none to Wall Street."""
    if simbolo:
        if mercato is not None:
            return mercato in ed.mercati
        return simbolo.endswith(EUROPA_SUFFISSI) == bool(ed.suffissi)  # not in the catalog: its Yahoo suffix
    return tipo in ("macro", "mercato_generale")


def segnali_scattati(body: dict[str, Any], real_ids: set[str]) -> list[tuple[str, str]]:
    """(symbol, strategy name) of the entries triggered now or at the last close in the «Segnali» payload
    (portfolios[].strategies[].symbols[]), on the real-money portfolios only, symbols already held left out; one
    per symbol. The payload's `distance` is in the indicator's own units (no common closeness measure): the
    entries not triggered are not told."""
    out: dict[str, str] = {}
    for pf in body.get("portfolios") or []:
        if str(pf.get("portfolio_id")) not in real_ids:
            continue
        for st in pf.get("strategies") or []:
            sname = _plain(st.get("name") or st.get("ref") or "", 60)
            for sy in st.get("symbols") or []:
                sym = sy.get("symbol")
                if sym and not sy.get("position") and (sy.get("triggered_now") or sy.get("triggered_closed")):
                    out.setdefault(sym, sname)
    return list(out.items())


_TICKER = re.compile(r"(?<![\w.])[A-Z]{2,5}(?:\.[A-Z]{1,2})?(?![\w]|\.\w)")


class Raccoglitore:
    def __init__(self, sm: async_sessionmaker[AsyncSession], redis: Any, qs: Any) -> None:
        self._sm = sm
        self._redis = redis
        self._qs = qs

    async def raccogli(self, ed: Edizione, now: datetime) -> Fatti:
        giorno = now.astimezone(ROME).date()
        f = Fatti(edizione=ed, giorno=giorno)
        names: dict[str, str] = {}
        markets: dict[str, str] = {}
        steps = (("indici", self._indici), ("conti", self._conti), ("operazioni", self._operazioni),
                 ("segnali", self._segnali), ("decisioni", self._decisioni), ("notizie", self._notizie))
        for name, step in steps:
            try:
                await step(ed, f, now, names, markets)
            except Exception:
                log.warning("podcast: facts part %s not read", name, exc_info=True)
                f.mancanti.append(name)
        f.nomi = dict(names)
        return f

    async def _instruments(self, s: AsyncSession, symbols: set[str], names: dict[str, str],
                           markets: dict[str, str]) -> None:
        want = [x for x in symbols if x and x not in markets]
        if not want:
            return
        for sym, name, market in (await s.execute(
                select(Instrument.symbol, Instrument.name, Instrument.market).where(Instrument.symbol.in_(want)))).all():
            names[sym] = parole.nome_titolo(sym, name)
            markets[sym] = market

    def _name(self, sym: str, names: dict[str, str]) -> str:
        return names.get(sym) or parole.nome_titolo(sym, None)

    async def _indici(self, ed: Edizione, f: Fatti, now: datetime, names, markets) -> None:
        if self._qs is None:
            return
        changes = await self._qs.get_day_changes([s for s, _ in ed.indici])
        for sym, spoken in ed.indici:
            c = changes.get(sym)
            if c is None or not c.prev_close:
                continue
            f.indici.append(Indice(spoken, sym, (c.last / c.prev_close - 1) * 100))

    async def _real_portfolios(self, s: AsyncSession) -> list[tuple[Portfolio, str]]:
        return list((await s.execute(
            select(Portfolio, BrokerLink.kind).join(BrokerLink, BrokerLink.id == Portfolio.broker_link_id)
            .where(Portfolio.id.in_(real_money_portfolio_ids())).order_by(Portfolio.name))).all())

    async def _conti(self, ed: Edizione, f: Fatti, now: datetime, names, markets) -> None:
        async with self._sm() as s:
            for p, kind in await self._real_portfolios(s):
                try:
                    async with s.begin_nested():
                        v = await value_portfolio(s, self._qs, p.id, redis=self._redis,
                                                  broker_marks=True)
                        stops = await _stops(s, p.id) if v.positions else {}
                        pnl = await day_pnl_detail(s, self._qs, p, v) if kind in ed.conti else None
                except Exception:
                    log.warning("podcast: portfolio %s not valued", p.id, exc_info=True)
                    if kind in ed.conti:
                        f.conti.append(Conto(_account_name(p), None, None))
                    continue
                if pnl is not None:
                    f.conti.append(Conto(_account_name(p), pnl.pnl, pnl.pct))
                await self._instruments(s, {x.symbol for x in v.positions}, names, markets)
                for x in v.positions:
                    if markets.get(x.symbol) not in ed.mercati:
                        continue
                    cost = abs(x.qty) * x.avg_price
                    pct = (x.unrealized_pnl / cost * 100) if cost else None
                    stop = stops.get((x.symbol, "sell" if x.qty > 0 else "buy"))
                    f.posizioni.append(Posizione(x.symbol, self._name(x.symbol, names), x.qty, x.unrealized_pnl_eur,
                                                 pct, stop, x.currency, _account_name(p)))

    async def _operazioni(self, ed: Edizione, f: Fatti, now: datetime, names, markets) -> None:
        start = datetime.combine(f.giorno, time(0), tzinfo=ROME).astimezone(UTC)
        async with self._sm() as s:
            rows = (await s.execute(
                select(Fill, Portfolio.name, Instrument.market, Instrument.currency, Instrument.name)
                .join(Portfolio, Portfolio.id == Fill.portfolio_id)
                .join(Instrument, Instrument.symbol == Fill.symbol)
                .where(Fill.portfolio_id.in_(real_money_portfolio_ids()), Fill.created_at >= start,
                       Fill.created_at <= now, Instrument.market.in_(ed.mercati))
                .order_by(Fill.created_at))).all()
            for fill, pname, market, ccy, iname in rows:
                names.setdefault(fill.symbol, parole.nome_titolo(fill.symbol, iname))
                markets.setdefault(fill.symbol, market)
                f.operazioni.append(Operazione(fill.symbol, names[fill.symbol], str(fill.side), fill.qty, fill.price,
                                               ccy, " ".join(pname.split())))
            f.ordini_aperti = int(await s.scalar(
                select(func.count()).select_from(Order).join(Instrument, Instrument.symbol == Order.symbol)
                .where(Order.portfolio_id.in_(real_money_portfolio_ids()), Order.status.in_(OPEN_STATUSES),
                       Order.parent_id.is_(None), Order.type.not_in(STOP_TYPES),
                       Instrument.market.in_(ed.mercati))) or 0)

    async def _segnali(self, ed: Edizione, f: Fatti, now: datetime, names, markets) -> None:
        if self._redis is None:
            f.mancanti.append("segnali")
            return
        if self._qs is not None:  # a cold cache is computed (as the «Segnali» page), at most SIGNALS_WAIT_S
            body = await cached_body_within(self._redis, self._sm, self._qs, SIGNALS_WAIT_S)
        else:
            body = await cached_signals(self._redis)
        if not body:
            f.mancanti.append("segnali")
            return
        async with self._sm() as s:
            real = {str(x) for x in (await s.scalars(real_money_portfolio_ids())).all()}
            found = segnali_scattati(body, real)
            await self._instruments(s, {x[0] for x in found}, names, markets)
        for sym, sname in found:
            if markets.get(sym) in ed.mercati:
                f.segnali.append(Segnale(sym, self._name(sym, names), sname, True))

    async def _decisioni(self, ed: Edizione, f: Fatti, now: datetime, names, markets) -> None:
        start = datetime.combine(f.giorno, time(0), tzinfo=ROME).astimezone(UTC)
        async with self._sm() as s:
            rows = (await s.scalars(
                select(Decision).where(Decision.created_at >= start, Decision.created_at <= now,
                                       or_(Decision.portfolio_id.is_(None),
                                           Decision.portfolio_id.in_(real_money_portfolio_ids())))
                .order_by(Decision.created_at))).all()
            testi = [_plain(d.subject or d.summary, 140) for d in rows]
            # the tickers named in the decisions («Ingresso PANW su REA»): their names, for the voice (E16)
            await self._instruments(s, {t for x in testi for t in _TICKER.findall(x)} - set(CONTI_PARLATI),
                                    names, markets)
        for d, testo in zip(rows, testi, strict=True):
            f.decisioni.append(Decisione(testo, d.outcome))

    async def _ours(self, s: AsyncSession) -> set[str]:
        held = set((await s.scalars(
            select(Order.symbol).where(Order.portfolio_id.in_(real_money_portfolio_ids()),
                                       Order.status.in_(OPEN_STATUSES)))).all())
        held |= set((await s.scalars(
            select(Position.symbol).where(Position.portfolio_id.in_(real_money_portfolio_ids()),
                                          Position.qty != 0))).all())
        return held

    async def _notizie(self, ed: Edizione, f: Fatti, now: datetime, names, markets) -> None:
        since = datetime.combine(f.giorno, NEWS_FROM, tzinfo=ROME).astimezone(UTC)
        if now - since < timedelta(hours=4):
            since = now - timedelta(hours=12)
        async with self._sm() as s:
            ours = await self._ours(s) | {x.simbolo for x in f.segnali}
            grave = or_(NewsClassification.grave_modello.is_(True), NewsClassification.grave_regola.is_(True))
            rows = (await s.execute(
                select(NewsClassification, NewsRow, Instrument.market, Instrument.name, NewsFactMember.fatto_id)
                .join(NewsRow, NewsRow.id == NewsClassification.news_id)
                .outerjoin(Instrument, Instrument.symbol == NewsClassification.simbolo)
                .outerjoin(NewsFactMember, NewsFactMember.news_id == NewsClassification.news_id)
                .where(NewsClassification.corrente.is_(True), NewsClassification.esito == "ok",
                       NewsRow.published_at >= since, NewsRow.published_at <= now,
                       or_(grave, NewsClassification.importanza >= 2))
                .order_by(NewsRow.published_at.desc()).limit(_NEWS_SCAN))).all()
        picked: list[tuple[tuple, Notizia]] = []
        titles: set[str] = set()
        subjects: dict[str, int] = {}
        facts: set[int] = set()
        for c, n, market, iname, fid in rows:
            if not news_market_ok(ed, c.simbolo, c.tipo, market):
                continue
            key = " ".join(n.title.lower().split())
            if key in titles or (fid is not None and fid in facts):  # one fact once, whatever its sources
                continue
            if fid is not None:
                facts.add(fid)
            if c.simbolo and subjects.get(c.simbolo, 0) >= 1:  # one per title
                continue
            titles.add(key)
            if c.simbolo:
                subjects[c.simbolo] = subjects.get(c.simbolo, 0) + 1
            is_grave = bool(c.grave_modello or c.grave_regola)
            nostra = bool(c.simbolo and c.simbolo in ours)
            nome = parole.nome_titolo(c.simbolo, iname) if c.simbolo else None
            item = Notizia(_plain(n.title, 300), c.simbolo, nome, c.tipo, c.direzione, is_grave, nostra,
                           riassunto=c.riassunto)
            picked.append(((not nostra, not is_grave, -(c.importanza or 0), -n.published_at.timestamp()), item))
        picked.sort(key=lambda x: x[0])
        f.notizie = [x for _, x in picked[:MAX_NOTIZIE]]

