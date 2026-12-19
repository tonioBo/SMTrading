"""The sentinel on the real-money accounts: after a round, a grave news item on a title held on a real-money portfolio
(REA, RIT: `real_money_portfolio_ids`), or in watch there, reaches Matteo on Telegram (spec «Sentinella»).

A row alerts when: grave (`rules.final_grave`: grave_regola, or grave_modello on a headline that is not an opinion or
valuation piece) AND a verified symbol AND `published_at` within MAX_AGE (a backfill after a shutdown only fills the
archive) AND the title is
- held: an open position (qty ≠ 0) on a real-money portfolio → «📌 IN PORTAFOGLIO · REA · 10 TSLA», or
- in watch (owner 09/12): not held on a real-money portfolio, but a strategy of a real-money portfolio shows an entry
  signal on it in the cached signals (the GET /api/signals answer, `cached_signals`: `triggered_closed` «scattato
  alla chiusura», else `triggered_now` «scatterebbe ora»; never computed from here: without a cache no signal
  counts), or an entry order of it rests there (a buy, FILLABLE_STATUSES, not reduce-only, not an OCO leg, role entry
  or none: the signals page's `open_entry`, read from the database) → «👀 IN OSSERVAZIONE · REA · segnale
  d'ingresso STR-406 (scatterebbe ora)» and «da tenere presente per l'ingresso». A held title with a signal too is
  IN PORTAFOGLIO, with a line «Anche in osservazione: …».
The row keeps which case it was (`avviso_per`: portafoglio | osservazione | indiretto, the page «Elaborazioni GPU»
shows it).

The enriched reading (spec 2026-12-10, prompt r3): the alert tells the Italian `riassunto`, the original headline
under it («Titolo originale: …»); a news item whose principale is not ours but which names a title held on a
real-money account as negatively hit (a secondary of `titoli`, direzione negativa) on a grave news item alerts that
title as «indiretto» (`avviso_per` indiretto; only held, never watch); the 6-hour bound counts it on that title. The
same fact told by several sources (`newsllm.fatti`) alerts once: a row whose fact already has a told member (an
alert or a summary line), or a member earlier in the same round, is left alone (no alert, no summary line).
At most one alert per symbol every ALERT_EVERY, whatever the case: the other grave rows of the symbol in that time
(the same story told by several sources) wait (`in_riepilogo`) and are told together, as lines, in one summary
message at the next round (`riepilogato`). At night the alerts ring too (owner 09/12: `LOUD_LIVE_HEADS`); the summary is sent silent.
Category `live` (a real-money message: never dropped as stale), origin `gpu` (the river's «Modello locale (GPU)»
node). Informative only: no trading decision follows from an alert.

The agents (owner 09/12 22:30): each alert sent (never a summary) is also a `news.grave` row (AGENT_ACTIVITY_TYPE)
of the activity feed of each real-money portfolio it names that an agent can access, the PM and the Risk Manager
reading the feed at every cycle: the portfolio's own case (portafoglio with its qty and result, or osservazione with
its reasons), the headline, link, tipo and motivo. Marked as already told on Telegram (`queued`, the alert's outbox
row): the Notifier never repeats it, the planner never sends it again. A portfolio no agent can access gets no row
(it would be a leak, `sentinel.checks`). A news the agents may not read (`protezione`) keeps only its facts there:
the Telegram message and the page have its text. Bounded like the alerts: one per symbol every ALERT_EVERY.

The position's result is read from the quote cache (no provider call): «risultato non disponibile» without a quote."""

import logging
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from smtrading.activity.mapping import MAX_SUMMARY
from smtrading.activity.models import Activity, ActivityLevel, TelegramState
from smtrading.activity.service import jsonb_safe
from smtrading.agents.access import portfolios_with_agents
from smtrading.engine.models import FILLABLE_STATUSES, Order, OrderSide
from smtrading.marketdata.cache import read_quote
from smtrading.newsllm import rules
from smtrading.newsllm.models import NewsClassification, NewsFactMember, NewsText
from smtrading.portfolios.models import Portfolio, real_money_portfolio_ids
from smtrading.positions.models import Position
from smtrading.protezione import registro as protezione
from smtrading.protezione.guardia import AVVISO
from smtrading.storico.dati_models import NewsRow
from smtrading.telegram.models import TelegramOutbox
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
Watch = tuple[str, str]  # (portfolio, why: «segnale d'ingresso STR-406 (scatterebbe ora)» | «ordine d'ingresso aperto»)
HELD, WATCHED, INDIRECT = "portafoglio", "osservazione", "indiretto"
WATCH_NOTE = "Da tenere presente per l'ingresso: non è in posizione su un conto reale."
AGENT_ACTIVITY_TYPE = "news.grave"
AGENT_TITLE_MAX = 300
AGENT_NOTE = ("Avviso della sentinella notizie (modello locale), già inviato su Telegram: è l'opinione del modello, "
              "non un ordine. Verifica la notizia prima di agire.")


def _qty(q: Decimal) -> str:
    s = format(q.normalize(), "f")
    return s.replace(".", ",")


def _pct(p: Decimal) -> str:
    v = p.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    return f"{'+' if v > 0 else ''}{format(v, 'f').replace('.', ',')}%"


def _watch_text(watch: list[Watch]) -> str:
    """«REA · segnale d'ingresso STR-406 (scatterebbe ora), ordine d'ingresso aperto; RIT · …» (per portfolio, in
    order of appearance)."""
    per: dict[str, list[str]] = {}
    for name, why in watch:
        if why not in per.setdefault(name, []):
            per[name].append(why)
    return "; ".join(f"{name} · {', '.join(whys)}" for name, whys in per.items())


def render_alert(*, symbol: str, title: str, link: str | None, tipo: str | None, motivo: str | None,
                 holdings: list[Holding], watch: list[Watch] | None = None, riassunto: str | None = None,
                 indiretto_da: str | None = None) -> str:
    """Held (`holdings` not empty): «📌 IN PORTAFOGLIO», the signals in `watch` mentioned; else «👀 IN OSSERVAZIONE».
    `riassunto`: told first, the headline under it; `indiretto_da`: the news item is on that title (or «altro»), it
    hits `symbol` indirectly."""
    watch = watch or []
    if holdings:
        head = "📌 IN PORTAFOGLIO · " + "; ".join(f"{name} · {_qty(qty)} {symbol}" for name, qty, _ in holdings)
    else:
        head = "👀 IN OSSERVAZIONE · " + _watch_text(watch)
    what = (f"🗞 REALE · notizia grave che tocca {symbol} (indiretto: la notizia è su {indiretto_da})"
            if indiretto_da else f"🗞 REALE · notizia grave su {symbol}")
    lines = [head, what]
    if riassunto:
        lines += [riassunto[:TITLE_MAX], f"Titolo originale: {title[:TITLE_MAX]}"]
    else:
        lines.append(title[:TITLE_MAX])
    for name, qty, pct in holdings:
        lines.append(f"{name}: {_qty(qty)} in posizione, "
                     + (_pct(pct) if pct is not None else "risultato non disponibile"))
    if holdings and watch:
        lines.append(f"Anche in osservazione: {_watch_text(watch)}")
    elif not holdings:
        lines.append(WATCH_NOTE)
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


async def _watch(session: AsyncSession, redis: Any, symbols: set[str]) -> dict[str, list[Watch]]:
    """Per symbol, the real-money portfolios' entry signals in the cached signals and their resting entry orders."""
    if not symbols:
        return {}
    real = {str(i) for i in await session.scalars(real_money_portfolio_ids())}
    out: dict[str, list[Watch]] = defaultdict(list)
    body = None
    if redis is not None and real:
        # imported here: the admin package imports much (the worker needs only this reader)
        from smtrading.admin.routes_signals import cached_signals

        try:
            body = await cached_signals(redis)
        except Exception:  # a broken cache never stops the alerts on the holdings
            log.warning("news sentinel: signals cache unreadable", exc_info=True)
    for g in (body or {}).get("portfolios") or []:
        if str(g.get("portfolio_id")) not in real:
            continue
        name = g.get("portfolio_code") or g.get("portfolio_name") or "?"
        for st in g.get("strategies") or []:
            for row in st.get("symbols") or []:
                sym = str(row.get("symbol") or "").upper()
                if sym not in symbols:
                    continue
                when = ("scattato alla chiusura" if row.get("triggered_closed")
                        else "scatterebbe ora" if row.get("triggered_now") else None)
                if when:
                    out[sym].append((name, f"segnale d'ingresso {st.get('ref')} ({when})"))
    if real:
        orders = (await session.execute(
            select(Order.symbol, Portfolio.code, Portfolio.name).join(Portfolio, Portfolio.id == Order.portfolio_id)
            .where(Order.portfolio_id.in_(real_money_portfolio_ids()), Order.symbol.in_(symbols),
                   Order.side == OrderSide.buy, Order.status.in_(FILLABLE_STATUSES), Order.reduce_only.is_(False),
                   Order.oco_group_id.is_(None), Order.role.is_(None) | (Order.role == "entry"))
            .distinct().order_by(Portfolio.name))).all()
        for sym, code, name in orders:
            out[sym].append((code or name, "ordine d'ingresso aperto"))
    return out


async def _send(session: AsyncSession, text: str) -> TelegramOutbox:
    return await enqueue(session, source=SOURCE, category=LIVE_CATEGORY, level="warning", text=text)


async def _tell_agents(session: AsyncSession, *, symbol: str, c: NewsClassification, n: NewsRow,
                       holdings: list[Holding], watch: list[Watch], sent: TelegramOutbox,
                       indiretto: bool = False) -> int:
    """The alert's `news.grave` feed rows, one per named real-money portfolio an agent can access."""
    held = {name: (qty, pct) for name, qty, pct in holdings}
    watched: dict[str, list[str]] = defaultdict(list)
    for name, why in watch:
        if why not in watched[name]:
            watched[name].append(why)
    labels = set(held) | set(watched)
    if not labels:
        return 0
    found = (await session.execute(
        select(Portfolio.id, Portfolio.code, Portfolio.name)
        .where(Portfolio.id.in_(real_money_portfolio_ids()),
               or_(Portfolio.code.in_(labels), Portfolio.name.in_(labels))))).all()
    by_label = {(code or name): pid for pid, code, name in found if (code or name) in labels}
    reachable = await portfolios_with_agents(session, by_label.values())
    body = await session.scalar(select(NewsText.testo).where(NewsText.news_id == n.id))
    hidden = await protezione.trattenuta(session, n, c.motivo, c.riassunto, body)
    title = AVVISO if hidden else (n.title or "")[:AGENT_TITLE_MAX]
    rows = 0
    for label, pid in sorted(by_label.items()):
        if pid not in reachable:
            continue
        data: dict[str, Any] = {"symbol": symbol, "caso": HELD if label in held else WATCHED, "titolo": title,
                                "tipo": c.tipo}
        if hidden:
            data["testo_trattenuto"] = True
        else:
            data |= {"link": n.link, "motivo": c.motivo} | ({"riassunto": c.riassunto} if c.riassunto else {})
        if indiretto:
            data["indiretto"] = True
            data["simbolo_notizia"] = c.simbolo
        if label in held:
            qty, pct = held[label]
            data["qty"] = format(qty.normalize(), "f")
            data["risultato_pct"] = (format(pct.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP), "f")
                                     if pct is not None else None)
        if watched.get(label):
            data["osservazione"] = watched[label]
        data["news_id"] = n.id
        data["nota"] = AGENT_NOTE
        case = "in portafoglio" if label in held else "in osservazione"
        session.add(Activity(type=AGENT_ACTIVITY_TYPE, level=ActivityLevel.warning.value, agent_id=None,
                             portfolio_id=pid, summary=f"NOTIZIA GRAVE · {symbol} · {case} · {title}"[:MAX_SUMMARY],
                             data=jsonb_safe(data), telegram=TelegramState.queued.value, outbox_id=sent.id))
        rows += 1
    return rows


def _subject(c: NewsClassification) -> str:
    """The title a row was told about: its principale, or the held secondary of an indirect alert."""
    if c.avviso_per == INDIRECT:
        return next((t["simbolo"] for t in c.titoli or [] if t.get("simbolo") != c.simbolo
                     and t.get("direzione") == "negativa"), c.simbolo or "?")
    return c.simbolo or "?"


def _negative_secondaries(c: NewsClassification) -> list[str]:
    return [t["simbolo"] for t in c.titoli or []
            if isinstance(t, dict) and t.get("simbolo") and t.get("simbolo") != c.simbolo
            and t.get("ruolo") != "principale" and t.get("direzione") == "negativa"]


async def _facts(session: AsyncSession, news_ids: list[int]) -> tuple[dict[int, int], set[int]]:
    """(news id → its fact, the facts already told: a member with a row alerted or in a summary)."""
    if not news_ids:
        return {}, set()
    of = dict((await session.execute(select(NewsFactMember.news_id, NewsFactMember.fatto_id)
                                      .where(NewsFactMember.news_id.in_(news_ids)))).all())
    if not of:
        return {}, set()
    told = set((await session.scalars(
        select(NewsFactMember.fatto_id).join(NewsClassification, NewsClassification.news_id == NewsFactMember.news_id)
        .where(NewsFactMember.fatto_id.in_(set(of.values())), NewsClassification.avviso.is_not(None),
               NewsFactMember.news_id.not_in(news_ids)))).all())
    return of, told


async def _last_alert(session: AsyncSession, symbol: str) -> datetime | None:
    """The last alert on `symbol`: as the principale (any case but indiretto), or indirectly."""
    return await session.scalar(select(func.max(NewsClassification.avvisato_at)).where(
        NewsClassification.avviso == "inviato",
        or_(and_(NewsClassification.simbolo == symbol,
                 or_(NewsClassification.avviso_per.is_(None), NewsClassification.avviso_per != INDIRECT)),
            and_(NewsClassification.avviso_per == INDIRECT, NewsClassification.simboli.contains([symbol])))))


async def _summary(session: AsyncSession) -> int:
    waiting = (await session.execute(
        select(NewsClassification, NewsRow.title).join(NewsRow, NewsRow.id == NewsClassification.news_id)
        .where(NewsClassification.avviso == "in_riepilogo")
        .order_by(NewsRow.published_at, NewsClassification.id))).all()
    if not waiting:
        return 0
    await _send(session, render_summary([(_subject(c), c.riassunto or t) for c, t in waiting]))
    for c, _ in waiting:
        c.avviso = "riepilogato"
    return len(waiting)


async def sentinel_alerts(session: AsyncSession, redis: Any, row_ids: list[int], *,
                          now: datetime) -> dict[str, int]:
    """Sends the waiting summary, then the alerts of the rows `row_ids` (this round's). The caller commits."""
    told_n = await _summary(session)
    sent = 0
    told = aliased(NewsClassification)
    late = await _late_in_round(session, redis, row_ids, now=now) if row_ids else 0
    if row_ids:
        cands = (await session.execute(
            select(NewsClassification, NewsRow).join(NewsRow, NewsRow.id == NewsClassification.news_id)
            .where(NewsClassification.id.in_(row_ids), NewsClassification.esito == "ok",
                   NewsClassification.avviso.is_(None),
                   or_(NewsClassification.simbolo.is_not(None), NewsClassification.simboli != []),
                   or_(NewsClassification.grave_modello.is_(True), NewsClassification.grave_regola.is_(True)),
                   NewsRow.published_at >= now - MAX_AGE,
                   ~exists().where(told.news_id == NewsClassification.news_id, told.id != NewsClassification.id,
                                   told.avviso.is_not(None)))  # already told under another version
            .order_by(NewsRow.published_at.desc(), NewsClassification.id))).all()
        fact_of, facts_told = await _facts(session, [n.id for _, n in cands])
        groups: dict[str, list[tuple[NewsClassification, NewsRow]]] = defaultdict(list)
        indirect: dict[str, list[tuple[NewsClassification, NewsRow]]] = defaultdict(list)
        seen: set[tuple[int, str]] = set()  # (fact, title) taken by an earlier row of this round

        def first_of_fact(fid: int | None, symbol: str) -> bool:
            """One row per fact and title: a fact told by several sources alerts once on each title it touches
            (a source whose reading names no held title does not hide another source's)."""
            if fid is None:
                return True
            if (fid, symbol) in seen:
                return False
            seen.add((fid, symbol))
            return True

        for c, n in cands:
            if not rules.final_grave(n.title, grave_modello=c.grave_modello, grave_regola=c.grave_regola):
                continue
            fid = fact_of.get(n.id)
            if fid is not None and fid in facts_told:  # the same fact told already, in an earlier round
                continue
            if c.simbolo and first_of_fact(fid, c.simbolo):
                groups[c.simbolo].append((c, n))
            for sec in _negative_secondaries(c):
                if first_of_fact(fid, f"~{sec}"):
                    indirect[sec].append((c, n))
        watching = await _watch(session, redis, set(groups))
        for symbol, items in groups.items():
            holdings = await _holdings(session, redis, symbol)
            watch = watching.get(symbol, [])
            if not holdings and not watch:
                continue
            kind = HELD if holdings else WATCHED
            last = await _last_alert(session, symbol)
            rest = items
            if last is None or now - last >= ALERT_EVERY:
                c, n = items[0]
                row = await _send(session, render_alert(symbol=symbol, title=n.title, link=n.link, tipo=c.tipo,
                                                        motivo=c.motivo, holdings=holdings, watch=watch,
                                                        riassunto=c.riassunto))
                await _tell_agents(session, symbol=symbol, c=c, n=n, holdings=holdings, watch=watch, sent=row)
                c.avviso, c.avvisato_at, c.avviso_per = "inviato", now, kind
                sent += 1
                rest = items[1:]
            for c, _ in rest:
                c.avviso, c.avviso_per = "in_riepilogo", kind
        for symbol, items in indirect.items():  # held titles hit by a grave news item on another company
            items = [(c, n) for c, n in items if c.avviso is None]
            if not items:
                continue
            holdings = await _holdings(session, redis, symbol)
            if not holdings:
                continue
            last = await _last_alert(session, symbol)
            if last is not None and now - last < ALERT_EVERY:
                continue  # told in the last 6 hours: the agents find it with get_news
            c, n = items[0]
            row = await _send(session, render_alert(symbol=symbol, title=n.title, link=n.link, tipo=c.tipo,
                                                    motivo=c.motivo, holdings=holdings, riassunto=c.riassunto,
                                                    indiretto_da=c.simbolo or "altro"))
            await _tell_agents(session, symbol=symbol, c=c, n=n, holdings=holdings, watch=[], sent=row,
                               indiretto=True)
            c.avviso, c.avvisato_at, c.avviso_per = "inviato", now, INDIRECT
            sent += 1
    await session.flush()
    if sent or told_n:
        log.info("news sentinel: %d alert(s), %d news in a summary", sent, told_n)
    out = {"avvisi": sent, "riepilogo": told_n}
    if late:
        out["tardive"] = late
    return out


# -- the titles of the real-money accounts, and the grave news that reach them late (review 15/12) ------------------


async def real_money_symbols(session: AsyncSession, redis: Any) -> set[str]:
    """The titles of the real-money accounts (REA, RIT): held (qty ≠ 0), with an open order (FILLABLE_STATUSES, any
    side), or with an entry signal of a real-money strategy in the cached signals (with `redis`; never computed here).
    The «storico dati» job reads their news first, every pass; the daily summary lists their late grave news."""
    real = real_money_portfolio_ids()
    out = set((await session.scalars(
        select(Position.symbol).where(Position.portfolio_id.in_(real), Position.qty != 0).distinct())).all())
    out |= set((await session.scalars(
        select(Order.symbol).where(Order.portfolio_id.in_(real_money_portfolio_ids()),
                                   Order.status.in_(FILLABLE_STATUSES)).distinct())).all())
    if redis is not None:
        ids = {str(i) for i in await session.scalars(real_money_portfolio_ids())}
        if ids:
            from smtrading.admin.routes_signals import cached_signals

            try:
                body = await cached_signals(redis)
            except Exception:
                log.warning("news sentinel: signals cache unreadable", exc_info=True)
                body = None
            for g in (body or {}).get("portfolios") or []:
                if str(g.get("portfolio_id")) not in ids:
                    continue
                for st in g.get("strategies") or []:
                    for row in st.get("symbols") or []:
                        if row.get("triggered_now") or row.get("triggered_closed"):
                            sym = str(row.get("symbol") or "").upper()
                            if sym:
                                out.add(sym)
    return {s.upper() for s in out if s}


def _late_rows(read_at: Any) -> Any:
    """Grave, verified, `esito` ok, not told, whose news was older than MAX_AGE when read."""
    return (select(NewsClassification, NewsRow).join(NewsRow, NewsRow.id == NewsClassification.news_id)
            .where(NewsClassification.esito == "ok", NewsClassification.avviso.is_(None),
                   NewsClassification.simbolo.is_not(None),
                   or_(NewsClassification.grave_modello.is_(True), NewsClassification.grave_regola.is_(True)),
                   NewsRow.published_at < read_at - MAX_AGE))


async def _late_in_round(session: AsyncSession, redis: Any, row_ids: list[int], *, now: datetime) -> int:
    """This round's grave rows on a real-money title whose news is already older than MAX_AGE: never alerted (a stale
    alert would look fresh), but logged as a WARNING and listed in the daily summary (`late_real_news`)."""
    rows = (await session.execute(_late_rows(now).where(NewsClassification.id.in_(row_ids)))).all()
    rows = [(c, n) for c, n in rows
            if rules.final_grave(n.title, grave_modello=c.grave_modello, grave_regola=c.grave_regola)]
    if not rows:
        return 0
    ours = await real_money_symbols(session, redis)
    late = [(c, n) for c, n in rows if (c.simbolo or "").upper() in ours]
    for c, n in late:
        log.warning("news sentinel: grave news on %s arrived late (%s after publication), not alerted: %s",
                    c.simbolo, now - n.published_at, (n.title or "")[:120])
    return len(late)


@dataclass(frozen=True)
class LateNews:
    symbol: str
    title: str
    published_at: datetime
    read_at: datetime

    @property
    def delay(self) -> timedelta:
        return self.read_at - self.published_at


async def late_real_news(session: AsyncSession, redis: Any, *, since: datetime, now: datetime) -> list[LateNews]:
    """The grave news on a real-money title (`real_money_symbols`, as of now) read between `since` and `now` when
    already older than MAX_AGE: the sentinel did not alert them; the daily summary lists them (review 15/12). One per
    news item, oldest reading first."""
    rows = (await session.execute(
        _late_rows(NewsClassification.classified_at)
        .where(NewsClassification.classified_at >= since, NewsClassification.classified_at <= now)
        .order_by(NewsClassification.classified_at, NewsClassification.id))).all()
    rows = [(c, n) for c, n in rows
            if rules.final_grave(n.title, grave_modello=c.grave_modello, grave_regola=c.grave_regola)]
    if not rows:
        return []
    ours = await real_money_symbols(session, redis)
    out: list[LateNews] = []
    seen: set[int] = set()
    for c, n in rows:
        if n.id in seen or (c.simbolo or "").upper() not in ours:
            continue
        seen.add(n.id)
        out.append(LateNews(c.simbolo or "?", n.title or "", n.published_at, c.classified_at))
    return out


async def alerts_today(session: AsyncSession, since: datetime) -> int:
    return int(await session.scalar(select(func.count()).select_from(NewsClassification).where(
        NewsClassification.avviso == "inviato", NewsClassification.avvisato_at >= since)) or 0)


__all__ = ["AGENT_ACTIVITY_TYPE", "AGENT_NOTE", "ALERT_EVERY", "HELD", "INDIRECT", "MAX_AGE", "WATCHED", "LateNews",
           "alerts_today", "late_real_news", "real_money_symbols", "render_alert", "render_summary", "sentinel_alerts"]
