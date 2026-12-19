"""The control before a run (E19, owner 15/12/2026): no model, the same data the agent would read
with its MCP tools (the tools' own functions, called as that agent: same portfolios, same
permissions), plus a few of SMTrading's own checks (the protection alarm, the reconciliation).

Risk Manager, the run starts on any of: kill switch on; an active halt; a portfolio not `active`
(reduce-only, locked); a daily loss at 2/3 of its limit or more (its instructions' threshold); a
margin level not «ok»; a position without a valid stop (the protection alarm's check, real
portfolios); a confirmed difference with the broker; a stale quote or a plan closing on a
position; a new triggered alert; a new feed event of the kinds its cycle reads.

Portfolio Manager, the run starts on any of: an exit signal of an approved strategy on a held
symbol; an entry signal on a symbol not held and with no resting entry (whether there is a free
slot for it is the PM's own judgement: the run starts), unless the PM already saw that signal today
and nothing changed for it (`giri.segnali`, owner 18/12); a new grave news story on a held symbol; an entry order waiting
(`pending`/`queued`) to be kept or cancelled; a position closing at the end of a plan; a new
triggered alert; a new feed event of the kinds its cycle reads (kill_switch, halt.set,
halt.cleared, daily_loss among them: what lasts, a halt or a limit, wakes the PM once through its
event, not at every run while it lasts).

«New» = after the last run that started for that agent (`since`); for the news, not among
those seen at that run (`seen`). When a check fails, or its data are missing or stale (the
signals older than SIGNALS_MAX_AGE), the run starts («dubbio»): never a skipped run that would
have led to an order or a protection."""

import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.giri import segnali
from smtrading.giri.routines import PORTFOLIO_MANAGER, RISK_MANAGER

log = logging.getLogger(__name__)

SIGNALS_MAX_AGE = timedelta(minutes=15)  # the warmer refreshes every 10 minutes
DAILY_LOSS_NEAR = Decimal(2) / Decimal(3)
NEWS_LOOKBACK = timedelta(hours=2)  # a story classified late still counts once
MAX_ITEMS = 10  # per reason, in the register

# the feed events each cycle reads (docs/paperclip-agents, «Ciclo programmato»)
RM_FEED = frozenset({
    "daily_loss", "margin_warning", "liquidation", "kill_switch", "order.rejected", "order.filled",
    "order.canceled", "order.expired", "split_orders_canceled", "decision.risk_rule", "halt.set",
    "halt.cleared", "broker.reconciliation_mismatch", "news.grave", "cash.movement"})
PM_FEED = frozenset({
    "order.filled", "order.partially_filled", "order.rejected", "order.canceled", "order.expired",
    "daily_loss", "kill_switch", "halt.set", "halt.cleared", "split_orders_canceled", "decision.veto",
    "decision.approval", "decision.strategy", "decision.allocation", "decision.risk_rule", "news.grave"})
PM_FEED_PREFIXES = ("plan.",)


class Doubt(LookupError):
    """A section that cannot tell, with a text of ours for the register and the log (another exception's text
    is never shown: its type only)."""


@dataclass
class Reason:
    code: str
    text: str

    def dto(self) -> dict[str, str]:
        return {"codice": self.code, "testo": self.text}


@dataclass
class Facts:
    """What the control read; a section that failed is in `errors` (its field stays empty)."""
    kill_switch: bool = False
    halts: list[str] = field(default_factory=list)
    status: list[str] = field(default_factory=list)  # "<portfolio>: reduce_only (...)"
    daily_loss: list[str] = field(default_factory=list)
    margin: list[str] = field(default_factory=list)
    no_stop: list[str] = field(default_factory=list)
    broker_diff: list[str] = field(default_factory=list)
    stale: list[str] = field(default_factory=list)
    plan_closing: list[str] = field(default_factory=list)
    alerts: list[str] = field(default_factory=list)
    feed: list[str] = field(default_factory=list)
    exits: list[str] = field(default_factory=list)
    entries: list[str] = field(default_factory=list)
    entry_keys: list[str] = field(default_factory=list)  # every entry signal, new or already seen
    # what the next runs compare (`giri.segnali`); None: «solo segnali nuovi» off, or not the PM
    entry_info: dict[str, dict[str, str | None]] | None = None  # key -> {"prezzo"}
    places: dict[str, list[str]] | None = None  # portfolio id -> symbols taking a place
    buying: dict[str, dict[str, Any]] | None = None  # portfolio id -> status and limits
    entries_seen: dict[str, list[str]] = field(default_factory=dict)  # HH:MM -> labels, not in `entries`
    news: list[str] = field(default_factory=list)
    news_ids: list[str] = field(default_factory=list)
    pending_entries: list[str] = field(default_factory=list)
    signals_as_of: str | None = None
    incomplete: list[str] = field(default_factory=list)  # "REA STR-1: MSFT": strategies with symbols not evaluated
    errors: list[str] = field(default_factory=list)
    error_texts: dict[str, str] = field(default_factory=dict)  # section -> why (`Doubt`)


@dataclass
class Verdict:
    go: bool
    perche: str  # controllo | dubbio | niente
    reasons: list[Reason]
    controlli: dict[str, Any]


def _cut(items: list[str]) -> str:
    more = f" e altri {len(items) - MAX_ITEMS}" if len(items) > MAX_ITEMS else ""
    return ", ".join(items[:MAX_ITEMS]) + more


def decide(role: str, f: Facts) -> Verdict:
    """The verdict from the facts (pure)."""
    found: list[Reason] = []

    def add(code: str, label: str, items: list[str]) -> None:
        if items:
            found.append(Reason(code, f"{label}: {_cut(items)}"))

    if role == RISK_MANAGER:  # what lasts: every RM run; the PM gets their feed events
        if f.kill_switch:
            found.append(Reason("kill_switch", "kill switch attivo"))
        add("halt", "blocco attivo", f.halts)
        add("stato", "portafoglio non attivo", f.status)
        add("perdita_giornaliera", "perdita giornaliera vicina al limite (2/3 o più)", f.daily_loss)
        add("margine", "margine non a posto", f.margin)
    add("feed", "eventi nuovi nel feed", f.feed)
    add("allarmi", "allarmi nuovi", f.alerts)
    add("chiusura_piano", "posizione da chiudere a fine piano", f.plan_closing)
    if role == RISK_MANAGER:
        add("senza_stop", "posizione reale senza stop valido", f.no_stop)
        add("broker", "differenza confermata con il broker", f.broker_diff)
        add("quotazione_vecchia", "quotazione vecchia su una posizione", f.stale)
    else:
        add("uscita", "segnale d'uscita su un titolo tenuto", f.exits)
        add("ingresso", "segnale d'ingresso con posto libero", f.entries)
        add("notizia", "notizia grave nuova su un titolo tenuto", f.news)
        add("ingresso_in_attesa", "ingresso in attesa da decidere", f.pending_entries)
    controlli = {"segnali_ingresso": sorted(set(f.entry_keys)), "notizie": sorted(set(f.news_ids)),
                 "segnali_del": f.signals_as_of, "sezioni_fallite": list(f.errors)}
    if f.entry_info is not None:
        controlli["ingressi"] = f.entry_info
    if f.places is not None:
        controlli["posti_occupati"] = f.places
    if f.buying is not None:
        controlli["acquisti"] = f.buying
    if f.entries_seen:
        controlli["segnali_gia_visti"] = f.entries_seen
    if f.incomplete:
        controlli["strategie_incomplete"] = f.incomplete
    if f.errors:
        failed = ", ".join(f"{e}: {f.error_texts[e]}" if e in f.error_texts else e for e in f.errors)
        doubt = Reason("dubbio", f"controllo incompleto ({failed}): il giro parte")
        return Verdict(True, "dubbio", [*found, doubt], controlli)
    if found:
        return Verdict(True, "controllo", found, controlli)
    seen = [Reason("ingresso_gia_visto", f"segnale già visto alle {at}: {_cut(labels)}")
            for at, labels in sorted(f.entries_seen.items())]
    quiet = ["nessun evento nuovo nel feed", "nessun allarme nuovo"]
    if role == RISK_MANAGER:
        quiet += ["kill switch spento, nessun blocco", "limiti e margini a posto",
                  "stop presenti su ogni posizione reale", "nessuna differenza con il broker"]
    else:
        quiet += ["nessun segnale d'ingresso nuovo, nessun segnale d'uscita" if seen
                  else "nessun segnale d'ingresso o d'uscita", "nessuna notizia grave nuova sui titoli tenuti",
                  "nessun ingresso in attesa"]
    return Verdict(False, "niente", [*seen, *(Reason("niente", q) for q in quiet)], controlli)


# -- reading the facts ----------------------------------------------------------------------

def _num(v: Any) -> Decimal | None:
    try:
        return Decimal(str(v)) if v is not None else None
    except (ArithmeticError, ValueError):
        return None


class _Reader:
    def __init__(self, session: AsyncSession, ctx, facts: Facts) -> None:
        self.session, self.ctx, self.facts = session, ctx, facts

    async def section(self, name: str, fn) -> None:
        try:
            await fn()
        except Exception as e:  # noqa: BLE001 - a failed section means «dubbio», never a skip
            log.warning("giri: control section %s failed: %s%s", name, type(e).__name__,
                        f": {e}" if isinstance(e, Doubt) else "")
            self.facts.errors.append(name)
            if isinstance(e, Doubt):
                self.facts.error_texts[name] = str(e)
            if not isinstance(e, SQLAlchemyError):
                return  # the transaction is still good: the next sections read on
            try:
                await self.session.rollback()
            except Exception:
                log.warning("giri: rollback after %s failed", name, exc_info=True)


async def read_facts(session: AsyncSession, redis, router, agent_id: uuid.UUID, role: str, *,
                     since: datetime | None, seen_news: set[str], now: datetime,
                     tz: str = "Europe/Rome", seen_entries: dict[str, segnali.Seen] | None = None) -> Facts:
    """The facts for `role`'s agent `agent_id`, through the MCP tools' functions (as that agent).
    `seen_entries`: the entry signals the PM saw today (None: every entry signal is a reason)."""
    from smtrading.activity.service import list_feed
    from smtrading.agents.service import agent_portfolio_ids
    from smtrading.engine import service as engine
    from smtrading.engine.models import OrderStatus
    from smtrading.engine.quotesource import MemoQuoteSource
    from smtrading.mcp.runtime import ToolCtx
    from smtrading.mcp.tools_alerts import _get_triggered_alerts
    from smtrading.mcp.tools_halt import _get_trading_halt
    from smtrading.mcp.tools_market import _held_symbols
    from smtrading.mcp.tools_portfolio import _positions, _risk_limits
    from smtrading.newsllm import agenti as news_agenti
    from smtrading.portfolios.models import Portfolio
    from smtrading.protezione.registro import titolo_per_agenti
    from smtrading.risk.settings import is_kill_switch_on

    ctx = ToolCtx(session, agent_id, MemoQuoteSource(router), redis, router)
    f = Facts()
    r = _Reader(session, ctx, f)
    pids = await agent_portfolio_ids(session, agent_id)
    names = {p.id: (p.code or p.name) for p in await session.scalars(
        select(Portfolio).where(Portfolio.id.in_(pids)))} if pids else {}
    if since is None:
        f.errors.append("nessun giro precedente")

    async def kill() -> None:
        f.kill_switch = await is_kill_switch_on(session)

    async def halts() -> None:
        out = await _get_trading_halt(ctx, None)
        f.halts = [f"{h.get('portfolio') or 'tutti'} ({h.get('reason')})" for h in out["halts"]]

    async def risk() -> None:
        for pid in pids:
            name = names.get(pid, str(pid))
            lim = await _risk_limits(ctx, str(pid))
            if str(lim.get("status")) != "active":
                f.status.append(f"{name}: {lim.get('status')} ({lim.get('reduce_only_reason') or '-'})")
            loss = lim.get("daily_loss") or {}
            cur, cap = _num(loss.get("current_eur")), _num(loss.get("limit_eur"))
            if cur is not None and cap is not None and cap > 0 and cur >= cap * DAILY_LOSS_NEAR:
                f.daily_loss.append(f"{name} {cur}/{cap} €")
            level = (lim.get("margin") or {}).get("margin_level")
            if level not in (None, "ok"):
                f.margin.append(f"{name}: {level}")

    async def positions() -> None:
        for pid in pids:
            name = names.get(pid, str(pid))
            for p in await _positions(ctx, str(pid)):
                if p.get("stale"):
                    f.stale.append(f"{name} {p['symbol']}")
                if p.get("plan_closing"):
                    f.plan_closing.append(f"{name} {p['symbol']}")

    async def protection() -> None:
        from smtrading.positions.protection import find_problems

        found, _ = await find_problems(session, now, ZoneInfo(tz))
        f.no_stop = [f"{names[x.position.portfolio_id]} {x.position.symbol}" for x in found
                     if x.position.portfolio_id in names and not x.position.simulated]

    async def broker() -> None:
        from smtrading.reconciliation.compare import MISMATCH
        from smtrading.reconciliation.models import ReconciliationCheck
        from smtrading.reconciliation.service import CONFIRM_CHECKS

        for pid in pids:
            last = await session.scalar(
                select(ReconciliationCheck).where(ReconciliationCheck.portfolio_id == pid)
                .order_by(ReconciliationCheck.ts.desc(), ReconciliationCheck.id.desc()).limit(1))
            if last is None:
                continue
            for item in last.items or []:
                if item.get("status") == MISMATCH and int(item.get("streak") or 0) >= CONFIRM_CHECKS:
                    f.broker_diff.append(f"{names.get(pid)}: {item.get('label') or item.get('key')}")

    async def alerts() -> None:
        if since is None:
            return
        out = await _get_triggered_alerts(ctx, since.isoformat(), None, 100)
        f.alerts = [f"{a.get('kind')} {(a.get('payload') or {}).get('symbol') or ''}".strip()
                    for a in out["alerts"]]

    async def feed() -> None:
        if since is None:
            return
        wanted = RM_FEED if role == RISK_MANAGER else PM_FEED
        items, _ = await list_feed(session, agent_id, since=since, limit=200)
        f.feed = [f"{i['type']} {i.get('portfolio') or ''}".strip() for i in items
                  if i["type"] in wanted or (role == PORTFOLIO_MANAGER and i["type"].startswith(PM_FEED_PREFIXES))]

    entries: list[tuple[str, str, str, Decimal | None]] = []  # key, label, symbol, price

    async def signals() -> None:
        from smtrading.admin.routes_signals import cached_signals
        from smtrading.mcp.tools_signals import active_signals

        body = await cached_signals(redis)
        try:
            as_of = datetime.fromisoformat(body["as_of"]) if body else None
        except (KeyError, TypeError, ValueError):
            as_of = None
        if as_of is None or now - as_of > SIGNALS_MAX_AGE:
            raise Doubt("segnali non aggiornati")
        f.signals_as_of = as_of.isoformat()
        rows = {str(p.id): p for p in await session.scalars(select(Portfolio).where(Portfolio.id.in_(pids)))}
        groups = active_signals(body, rows)["portfolios"]
        for g in groups:
            for s in g["signals"]:
                label = (f"{g.get('code') or g['portfolio']} {s['symbol']} ({s.get('strategy_id')}"
                         f"{', dati incompleti' if s.get('incomplete') else ''})")
                if s["side"] == "exit" and s["held"]:
                    f.exits.append(label)
                elif s["side"] == "entry" and not s["held"] and not s["open_entry"]:
                    f.entries.append(label)
                    key = f"{g['portfolio_id']}:{s.get('strategy_id')}:{s['symbol']}"
                    f.entry_keys.append(key)
                    entries.append((key, label, s["symbol"], segnali.price_of(s.get("last"))))
        # of a strategy with a symbol that could not be read active_signals gives the signals of the symbols it
        # evaluated (above); the others: the control cannot tell, so the run starts (revisione 16/12) for
        # - a held symbol: its exit (only the held symbol itself since 18/12, when a missing one of STR-503's 30
        #   symbols started all the runs of the day);
        # - any symbol in the last hour of its market, or of an unknown market: its entry (revisione 19/12);
        # - a strategy whose symbols are not known, in a portfolio that holds something
        blind, unread, unknown = [], {}, {}
        for g in groups:
            for s in g.get("not_evaluated_strategies", []):
                name = f"{g.get('code') or g['portfolio']} {s['strategy_id']}"
                f.incomplete.append(f"{name}: {_cut(s['symbols']) or s['status']}")
                blind += [f"{name}: {symbol}" for symbol in s["held"]]
                for symbol in set(s["symbols"]) - set(s["held"]):
                    unread.setdefault(symbol, []).append(f"{name}: {symbol}")
                if not s["symbols"]:
                    unknown.setdefault(g["portfolio_id"], []).append(f"{name}: titoli non noti")
        if unknown:
            places = await segnali.occupied_places(session, pids)
            blind += [x for pid, names_ in unknown.items() if places.get(pid) for x in names_]
        doubts = [f"titoli tenuti non valutati: {_cut(blind)}"] if blind else []
        if unread:
            market = await segnali.markets(session, unread)
            closing = [x for symbol in sorted(unread) for x in unread[symbol]
                       if symbol not in market or segnali.last_hour(market[symbol], now)]
            if closing:
                doubts.append(f"titoli non valutati nell'ultima ora della loro borsa: {_cut(closing)}")
        if doubts:
            raise Doubt("; ".join(doubts))

    async def already_seen() -> None:
        # `f.entries` changes only at the end: a failure leaves every signal as a reason
        places = await segnali.occupied_places(session, pids)
        f.entry_info = {key: {"prezzo": str(price) if price is not None else None} for key, _, _, price in entries}
        f.places = places
        buying_now = f.buying = await segnali.buying_conditions(session, pids)
        known = [s.fire for key, *_ in entries if (s := (seen_entries or {}).get(key)) is not None]
        deposits = await segnali.last_deposits(session, pids, min(known), now) if known else {}
        market = await segnali.markets(session, [symbol for _, _, symbol, _ in entries])
        fresh, seen_at = [], {}
        for key, label, symbol, price in entries:
            seen = (seen_entries or {}).get(key)
            deviation = await segnali.read_deviation(session, symbol, now) if seen is not None else None
            # an unknown market: whether it is the hour to buy cannot be told, the signal counts
            closing = symbol not in market or segnali.last_hour(market[symbol], now)
            pid = key.split(":", 1)[0]
            if not closing and segnali.why_new(seen, price, places.get(pid), deviation, buying_now.get(pid),
                                               deposits.get(pid)) is None:
                seen_at.setdefault(seen.at, []).append(label)
            else:
                fresh.append(label)
        f.entries, f.entries_seen = fresh, seen_at

    async def news() -> None:
        held = await _held_symbols(ctx)
        start = (since or now) - NEWS_LOOKBACK
        for row, _card in await news_agenti.gravi(session, held, start, 50):
            key = f"smt:{row.id}"
            f.news_ids.append(key)
            if key not in seen_news:
                f.news.append(f"{', '.join(row.symbols or [])}: {await titolo_per_agenti(session, row)}"[:160])

    async def pending() -> None:
        for pid in pids:
            for o in await engine.list_orders(session, pid, status=[OrderStatus.pending, OrderStatus.queued],
                                              limit=100):
                if o.role == "entry":
                    f.pending_entries.append(f"{names.get(pid)} {o.symbol}")

    if role == RISK_MANAGER:
        await r.section("kill switch", kill)
        await r.section("blocchi", halts)
        await r.section("limiti", risk)
    await r.section("posizioni", positions)
    await r.section("allarmi", alerts)
    await r.section("feed", feed)
    if role == RISK_MANAGER:
        await r.section("stop", protection)
        await r.section("broker", broker)
    else:
        await r.section("segnali", signals)
        if seen_entries is not None:
            await r.section("segnali già visti", already_seen)
        await r.section("notizie", news)
        await r.section("ingressi in attesa", pending)
    return f
