"""Real flow events of the «Fiume dei flussi», translated from records that already exist.

Read only: one bounded query per source, nothing written, nothing published.

    mcp_audit_log    an agent's call      agent → Paperclip → MCP → <dest> (→ MCP → Paperclip)
    orders           sent to a broker     Motore → BrokerSync → <broker>      (broker_sent_at);
                                          a system order (day close, plan close) starts at
                                          Sorveglianza
    orders           rejected             Motore → BrokerSync → <broker>, or MCP → Motore
    fills            executed             <broker> → BrokerSync → Motore, or Motore → Simulato
    auto_trades      an automatic entry   Prezzi → Regole automatiche → Motore (trigger_at)
    orders           a twin's order       Database → Gemelli senza agenti → Motore
                                          (created_at; source «gemello», smtrading.twins)
    intraday_triggers  a day signal       Prezzi → Sveglia in giornata → Paperclip (a task
                                          to the Portfolio Manager) or → Telegram (no
                                          agent); a skipped one stops at the Sveglia
    telegram_outbox  a system message     <origin> → Telegram (sent; the origin is the
                                          node in `source` "system:<origin>", Sorveglianza
                                          when untagged; agents' messages are already their
                                          `send_telegram` call, the wake's its wake event)
    mcp_audit_log    a portal action      Portale → Motore (orders), → Database (settings,
    (`admin:*`)                           portfolios…); the TV's and the test message's
                                          are drawn from tv_events and the outbox
    neurograph_exports  the nightly export  Database → Sestante («esportazione <tipo>»,
                                          the last attempt of each file)
    storico_sends    a «storico» day    Storico prezzi → Sestante («storico <tipo>», the
                                          last attempt of each day)
    tv_events        a screen sent to a TV  Portale → Schermo TV («schermata <nome>»,
                                          «rotazione», «spegnimento»)
    lab_nights       a lab night          Storico prezzi → Gabbia del Laboratorio → Database
                                          («segnali LAB-n», «codice in errore LAB-n»); a cage
                                          down stops at the Gabbia («gabbia ferma LAB-n»)
    backtests        a lab run finished   Storico prezzi → Gabbia del Laboratorio → Database
    (strategy lab)                        («prova LAB-n», «prova finale LAB-n»; by finished_at)

Per-minute totals (`flow.pulses`, read only when the caller passes redis; one event per minute
and kind, at the minute's end, with its `count`; their own budget, so they never crowd the
events above out of a window):

    conn             a connector's calls  <connector> → Prezzi or → Fonti dati («prezzi»,
                                          «barre», «lettura», …: marketdata.served)
    storico_w        the price history's  Prezzi → Storico prezzi («storico: N prezzi, M
                     writes               candele», `count` the flushes; error when a block
                                          failed or rows were dropped)
    storico_r        bars read back       Storico prezzi → Prezzi («candele dallo storico»)
    storico_d        the kept data        Prezzi / Fonti dati → Storico prezzi («storico: N notizie», …,
                     (storico.dati)       per minute, origin and kind)
    ng_send          a file to Sestante Prezzi → Sestante (barre1m, mercato), Database →
                                          Sestante (portafoglio)
    pc_task          a task for an agent  Sorveglianza → Paperclip (goal alerts, protections)
    pc_read          the Paperclip reader Paperclip → Database («costi e cicli»)
    tv_read          a TV reading a screen  Database or Prezzi («Mercati di oggi») → Schermo TV
    news_llm         the local model      Modello locale (GPU) → Storico prezzi («classificate: N notizie»,
                                          «recupero: …», «modello locale non raggiungibile»)

Orders, fills and automatic trades only of the real-money portfolios (`river_portfolio_ids`, the
general views' since owner 09/12; until then also those counted in the totals, flagged
`neurograph_export` and the Laboratorio, which the nightly export still sends); the agents' MCP
calls always (they are real traffic, also on a test portfolio). Of a call's parameters
only the symbol (`symbol`, or the first of `symbols`) leaves the database.

Event ids are stable (`mcp:<id>`, `order:<id>:sent`, `order:<id>:rejected`, `fill:<id>`,
`twin:<id>`, `wake:<id>`, `tg:<id>`, `auto:<id>`, `export:<tipo>:<giorno>:<versione>`,
`storico:<tipo>:<giorno>:<versione>`, `tv:<id>`, `portal:<id>`, `labnight:<ref>:<day>`, `labrun:<id>`,
`pulse:<minute>:<kind>:<values>:<outcome>`): the page polls with a time cursor and drops the ids it has seen.

Replay («moviola», `replay_events`): a closed window `from <= ts <= to` (an MCP call by
its start), paged by an opaque cursor, the (ts, id) of a page's last event.

Known trade-offs: an order re-sent to the broker keeps its id `order:<id>:sent` (the page,
having seen it, draws the first send only); a rejection's time is `orders.updated_at`
(a later touch of a rejected order moves it). Telegram rows carry no portfolio reference
(no column; `entities` is text formatting), so a system message about a hidden test
portfolio is not filtered out (the summaries already leave those portfolios out).
"""

from datetime import datetime, timedelta

from sqlalchemy import Interval, case, func, literal_column, select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.agents.models import McpAuditLog
from smtrading.autorules.tables import REJECTED as AUTO_REJECTED
from smtrading.autorules.tables import AutoTrade
from smtrading.backtest.models import Backtest, BacktestStatus
from smtrading.brokers.models import BrokerLink
from smtrading.engine.models import Fill, Order, OrderStatus
from smtrading.flow import pulses
from smtrading.flow.map import (
    ONE_WAY_DESTS,
    agent_key,
    broker_key,
    connector_hub,
    connector_key,
    destination,
    served_label,
)
from smtrading.intraday.models import FAILED as WAKE_FAILED
from smtrading.intraday.models import TELEGRAM as WAKE_TELEGRAM
from smtrading.intraday.models import WOKEN, IntradayTrigger
from smtrading.lab.models import LabNight
from smtrading.neurograph.models import NeurographExport
from smtrading.portfolios.models import river_portfolio_ids
from smtrading.storico.models import StoricoSend
from smtrading.telegram.models import OutboxStatus, TelegramOutbox
from smtrading.telegram.outbox import system_origin
from smtrading.tv.models import TvEvent

OVERLAP = timedelta(seconds=10)  # a poll re-reads this much before its cursor
FIRST_WINDOW = timedelta(minutes=15)  # the first poll (no cursor)
LIMIT_MIN, LIMIT_MAX, LIMIT_DEFAULT = 1, 2000, 500
RETURN_HOP = "risposta"
SYMBOL_MAX = 32  # a symbol longer than any real one is cut (an agent's argument)
AUTO_PREFIX = "smt-auto"  # client_order_id of an automatic rule's orders (entry and exits)


def _cap(symbol: str | None) -> str | None:
    return symbol[:SYMBOL_MAX] if symbol else symbol

# the category of a system message, in plain Italian (unknown: the category itself)
TELEGRAM_CATEGORY_IT = {
    "event": "avviso", "digest": "riepilogo", "daily": "riepilogo del giorno",
    "weekly": "riepilogo settimanale", "system": "messaggio di sistema", "test": "prova",
    "live": "conto reale", "agent": "messaggio", "twins": "riepilogo serale dei gemelli",
}

_MS = literal_column("interval '1 millisecond'", type_=Interval)


def _event(id_: str, ts: datetime, kind: str, who: str, path: list[str], hops: list[str],
           outcome: str = "ok", latency_ms: int | None = None,
           symbol: str | None = None) -> dict:
    return {"id": id_, "ts": ts, "kind": kind, "who": who, "path": path, "hops": hops,
            "outcome": outcome, "latency_ms": latency_ms, "symbol": symbol}


def mcp_path(agent: str, method: str) -> tuple[list[str], list[str]]:
    """The path and hop labels of one MCP call: forward hops carry the tool name, the
    return hops (calls that answer with data) «risposta»."""
    dest = destination(method)
    if dest == "mcp":
        return [agent, "pc", "mcp", "pc"], [method, method, RETURN_HOP]
    path = [agent, "pc", "mcp", dest]
    hops = [method, method, method]
    if dest not in ONE_WAY_DESTS:
        path += ["mcp", "pc"]
        hops += [RETURN_HOP, RETURN_HOP]
    return path, hops


async def _mcp(session: AsyncSession, since: datetime, until: datetime, limit: int, *,
               strict: bool = False) -> list[dict]:
    ts = (McpAuditLog.created_at - McpAuditLog.latency_ms * _MS).label("ts")
    symbols = McpAuditLog.params["symbols"]
    symbol = func.coalesce(
        McpAuditLog.params["symbol"].astext,
        case((func.jsonb_typeof(symbols) == "array", symbols[0].astext),
             (func.jsonb_typeof(symbols) == "string", symbols.astext)),
    ).label("symbol")
    # filtered on the row's write time: a long call (its row is written at the end) is
    # never lost behind the cursor; the page drops the ids it has already seen
    # (`strict`, the replay: on the call's start, a closed window)
    q = (select(McpAuditLog.id, McpAuditLog.agent_id, McpAuditLog.method,
                McpAuditLog.outcome, McpAuditLog.latency_ms, ts, symbol)
         .where(McpAuditLog.agent_id.is_not(None), ~McpAuditLog.method.like("admin:%"),
                McpAuditLog.created_at > since, ts <= until)
         .order_by(ts, McpAuditLog.id).limit(limit))
    if strict:
        q = q.where(ts > since)
    out = []
    for r in (await session.execute(q)).all():
        path, hops = mcp_path(agent_key(r.agent_id), r.method)
        out.append(_event(f"mcp:{r.id}", r.ts, "mcp", path[0], path, hops,
                          "ok" if r.outcome == "ok" else "error", r.latency_ms, _cap(r.symbol)))
    return out


SYSTEM_SOURCE = "system"  # orders.source of the system's own orders (day close, plan close, rules)


def _system_order(source: str | None, auto_rule_id, client_order_id: str | None) -> bool:
    """A system order that is not an automatic rule's (those start at «Regole automatiche»)."""
    return (source == SYSTEM_SOURCE and auto_rule_id is None
            and not (client_order_id or "").startswith(AUTO_PREFIX))


async def _orders_sent(session, since, until, limit) -> list[dict]:
    q = (select(Order.id, Order.symbol, Order.broker_sent_at, Order.source, Order.auto_rule_id,
                Order.client_order_id, BrokerLink.kind)
         .join(BrokerLink, BrokerLink.id == Order.broker_link_id)
         .where(Order.broker_sent_at > since, Order.broker_sent_at <= until,
                Order.portfolio_id.in_(river_portfolio_ids()))
         .order_by(Order.broker_sent_at, Order.id).limit(limit))
    out = []
    for r in (await session.execute(q)).all():
        path, hops, who = ["eng", "sync", broker_key(r.kind)], ["invio", f"ordine {r.symbol}"], "eng"
        if _system_order(r.source, r.auto_rule_id, r.client_order_id):
            path, hops, who = ["sorv", *path], ["ordine di sistema", *hops], "sorv"
        out.append(_event(f"order:{r.id}:sent", r.broker_sent_at, "order_sent", who, path, hops,
                          symbol=r.symbol))
    return out


async def _orders_rejected(session, since, until, limit) -> list[dict]:
    """Where a rejection is drawn, by the order's true origin: refused by the broker (it
    was sent) → Motore → BrokerSync → <broker>; an automatic rule's order → Regole → Motore;
    an agent's order → MCP → Motore; an admin/system order with a link → Motore →
    BrokerSync; an admin/system order without a link has no path to draw (no event)."""
    q = (select(Order.id, Order.symbol, Order.updated_at, Order.broker_sent_at,
                Order.broker_link_id, Order.source, Order.auto_rule_id,
                Order.client_order_id, BrokerLink.kind)
         .outerjoin(BrokerLink, BrokerLink.id == Order.broker_link_id)
         .where(Order.status == OrderStatus.rejected,
                Order.updated_at > since, Order.updated_at <= until,
                Order.portfolio_id.in_(river_portfolio_ids()))
         .order_by(Order.updated_at, Order.id).limit(limit))
    out = []
    for r in (await session.execute(q)).all():
        who = "eng"
        if r.kind is not None and r.broker_sent_at is not None:  # refused by the broker
            path = ["eng", "sync", broker_key(r.kind)]
            hops = ["invio", f"rifiutato {r.symbol}"]
        elif r.auto_rule_id is not None or (r.client_order_id or "").startswith(AUTO_PREFIX):
            path, hops, who = ["rules", "eng"], ["rifiutato"], "rules"
        elif r.source == "agent":
            path, hops = ["mcp", "eng"], ["rifiutato"]
        elif r.broker_link_id is not None:
            path, hops = ["eng", "sync"], ["rifiutato"]
        else:
            continue
        out.append(_event(f"order:{r.id}:rejected", r.updated_at, "order_rejected", who,
                          path, hops, "error", symbol=_cap(r.symbol)))
    return out


async def _fills(session, since, until, limit) -> list[dict]:
    q = (select(Fill.id, Fill.order_id, Fill.symbol, Fill.created_at, Fill.source,
                BrokerLink.kind)
         .join(Order, Order.id == Fill.order_id)
         .outerjoin(BrokerLink, BrokerLink.id == Order.broker_link_id)
         .where(Fill.created_at > since, Fill.created_at <= until,
                Fill.portfolio_id.in_(river_portfolio_ids()))
         .order_by(Fill.created_at, Fill.id).limit(limit))
    out = []
    for r in (await session.execute(q)).all():
        if r.kind is not None and r.source == "broker":
            path = [broker_key(r.kind), "sync", "eng"]
            hops = [f"eseguito {r.symbol}", "registrazione"]
        else:
            path, hops = ["eng", "sim"], [f"esecuzione simulata {r.symbol}"]
        # the order it fills, so a simulated order (no send event) opens its story
        out.append({**_event(f"fill:{r.id}", r.created_at, "fill", "eng", path, hops,
                             symbol=r.symbol), "order_id": str(r.order_id)})
    return out


async def _auto(session, since, until, limit) -> list[dict]:
    q = (select(AutoTrade.id, AutoTrade.symbol, AutoTrade.trigger_at, AutoTrade.status)
         .where(AutoTrade.trigger_at > since, AutoTrade.trigger_at <= until,
                AutoTrade.portfolio_id.in_(river_portfolio_ids()))
         .order_by(AutoTrade.trigger_at, AutoTrade.id).limit(limit))
    return [_event(f"auto:{r.id}", r.trigger_at, "auto", "rules", ["px", "rules", "eng"],
                   [f"scatto {r.symbol}", "entrata"],
                   "error" if r.status == AUTO_REJECTED else "ok", symbol=r.symbol)
            for r in (await session.execute(q)).all()]


TWINS_CATEGORY = "twins"  # the twins' evening recap (smtrading.twins.recap.CATEGORY)
TWIN_SOURCE = "gemello"  # orders.source of a twin's orders (smtrading.twins.core.SOURCE)


async def _twins(session, since, until, limit) -> list[dict]:
    """The orders of the twins without agents, when they were placed (after a market's
    close: they wait for the next session); their fills are the engine's simulated ones."""
    q = (select(Order.id, Order.symbol, Order.side, Order.status, Order.created_at)
         .where(Order.source == TWIN_SOURCE, Order.created_at > since,
                Order.created_at <= until,
                Order.portfolio_id.in_(river_portfolio_ids()))
         .order_by(Order.created_at, Order.id).limit(limit))
    out = []
    for r in (await session.execute(q)).all():
        side = "acquisto" if str(r.side) == "buy" else "vendita"
        out.append({**_event(f"twin:{r.id}", r.created_at, "twin", "twins",
                             ["db", "twins", "eng"],
                             ["strategie approvate", f"ordine {side} {r.symbol}"],
                             "error" if r.status == OrderStatus.rejected else "ok",
                             symbol=r.symbol), "order_id": str(r.id)})
    return out


async def _lab_prove(session, since, until, limit) -> list[dict]:
    """The orders of the Laboratorio's trial portfolios (owner 12/12, smtrading.lab.prove_job): the nightly signals
    executed by the rules, no agent; their fills are the engine's simulated ones. Hidden portfolios, drawn anyway:
    the river shows the path, not the money."""
    from smtrading.lab.models import LabProva
    q = (select(Order.id, Order.symbol, Order.side, Order.status, Order.created_at)
         .where(Order.source == TWIN_SOURCE, Order.created_at > since, Order.created_at <= until,
                Order.portfolio_id.in_(select(LabProva.portfolio_id)))
         .order_by(Order.created_at, Order.id).limit(limit))
    out = []
    for r in (await session.execute(q)).all():
        side = "acquisto" if str(r.side) == "buy" else "vendita"
        out.append({**_event(f"prova:{r.id}", r.created_at, "lab_prova", "prove",
                             ["db", "prove", "eng"],
                             ["segnali notturni", f"ordine {side} {r.symbol}"],
                             "error" if r.status == OrderStatus.rejected else "ok",
                             symbol=r.symbol), "order_id": str(r.id)})
    return out


# why a trigger woke nobody (intraday.models outcomes), in plain Italian
WAKE_SKIPPED_IT = {"capped": "oltre il tetto di sveglie", "issue_open": "compito già aperto",
                   "no_agent": "nessun agente", "late": "in ritardo", "pending": "in corso"}


async def _wakes(session, since, until, limit) -> list[dict]:
    """The day signals of the exported portfolios (`intraday_triggers`, by created_at)."""
    q = (select(IntradayTrigger.id, IntradayTrigger.symbol, IntradayTrigger.rule,
                IntradayTrigger.outcome, IntradayTrigger.created_at)
         .where(IntradayTrigger.created_at > since, IntradayTrigger.created_at <= until,
                IntradayTrigger.portfolio_id.in_(river_portfolio_ids()))
         .order_by(IntradayTrigger.created_at, IntradayTrigger.id).limit(limit))
    out = []
    for r in (await session.execute(q)).all():
        signal = f"segnale d'{'entrata' if r.rule == 'entry' else 'uscita'} {r.symbol}"
        if r.outcome in (WOKEN, WAKE_FAILED):
            path, hops = ["px", "wake", "pc"], [signal, "compito al Portfolio Manager"]
        elif r.outcome == WAKE_TELEGRAM:
            path, hops = ["px", "wake", "tg"], [signal, "messaggio senza agente"]
        else:
            why = WAKE_SKIPPED_IT.get(r.outcome, r.outcome)
            path, hops = ["px", "wake"], [f"{signal} ({why})"]
        out.append(_event(f"wake:{r.id}", r.created_at, "wake", "wake", path, hops,
                          "error" if r.outcome == WAKE_FAILED else "ok",
                          symbol=_cap(r.symbol)))
    return out


WAKE_SOURCE = "system:wake"  # the wake's messages: already drawn by its wake event


async def _telegram(session, since, until, limit) -> list[dict]:
    """The system messages sent, from the node that sent them (`telegram.outbox.ORIGINS`)."""
    q = (select(TelegramOutbox.id, TelegramOutbox.category, TelegramOutbox.source,
                TelegramOutbox.sent_at)
         .where(TelegramOutbox.status == OutboxStatus.sent,
                ~TelegramOutbox.source.like("agent:%"), TelegramOutbox.source != WAKE_SOURCE,
                TelegramOutbox.sent_at > since, TelegramOutbox.sent_at <= until)
         .order_by(TelegramOutbox.sent_at, TelegramOutbox.id).limit(limit))
    out = []
    for r in (await session.execute(q)).all():
        # the twins' recap; any other: its origin
        src = "twins" if r.category == TWINS_CATEGORY else system_origin(r.source)
        out.append(_event(f"tg:{r.id}", r.sent_at, "telegram", src, [src, "tg"],
                          [TELEGRAM_CATEGORY_IT.get(r.category, r.category)]))
    return out


# a portal action (`admin:<area>.<action>` audit rows), by area: where it goes and its label
PORTAL_AREA = {
    "order": ("eng", "ordine dal portale"), "alert": ("eng", "ordine dal portale"),
    "kill_switch": ("eng", "blocco d'emergenza"), "halt": ("db", "blocco del trading"),
    "portfolio": ("db", "portafoglio"), "campaign": ("db", "campagna"),
    "agent": ("db", "impostazione di un agente"), "agent_doc": ("db", "istruzioni di un agente"),
    "auto_rules": ("db", "regole automatiche"), "intraday": ("db", "lavoro in giornata"),
    "watchlist": ("db", "liste di titoli"), "telegram": ("db", "impostazioni di Telegram"),
    "paperclip": ("db", "impostazioni di Paperclip"), "user": ("db", "utenti"),
    "backup": ("db", "backup"), "market_closure": ("db", "chiusure dei mercati"),
}
PORTAL_DEFAULT = ("db", "impostazione dal portale")
# drawn elsewhere (the TV: tv_events; the test message: the outbox) or not the portal at all
PORTAL_SKIPPED = ("admin:tv.%", "admin:telegram.test", "admin:cli")


def portal_route(method: str) -> tuple[str, str]:
    area = method.removeprefix("admin:").split(".", 1)[0]
    return PORTAL_AREA.get(area, PORTAL_DEFAULT)


async def _portal(session, since, until, limit) -> list[dict]:
    """A person's action in the portal (the `admin:*` audit rows; no name leaves the database)."""
    q = (select(McpAuditLog.id, McpAuditLog.method, McpAuditLog.outcome, McpAuditLog.created_at)
         .where(McpAuditLog.method.like("admin:%"),
                *(~McpAuditLog.method.like(m) for m in PORTAL_SKIPPED),
                McpAuditLog.created_at > since, McpAuditLog.created_at <= until)
         .order_by(McpAuditLog.created_at, McpAuditLog.id).limit(limit))
    out = []
    for r in (await session.execute(q)).all():
        dest, label = portal_route(r.method)
        out.append(_event(f"portal:{r.id}", r.created_at, "portal", "portal", ["portal", dest], [label],
                          "ok" if r.outcome == "ok" else "error"))
    return out


async def _exports(session, since, until, limit) -> list[dict]:
    """The nightly export's files to Sestante: a file sent again (a retry) keeps its id
    and moves to its last attempt."""
    q = (select(NeurographExport.kind, NeurographExport.day, NeurographExport.version,
                NeurographExport.status, NeurographExport.sent_at)
         .where(NeurographExport.sent_at > since, NeurographExport.sent_at <= until)
         .order_by(NeurographExport.sent_at, NeurographExport.kind).limit(limit))
    return [_event(f"export:{r.kind}:{r.day.isoformat()}:{r.version}", r.sent_at, "export",
                   "db", ["db", "ng"], [f"esportazione {r.kind}"],
                   "ok" if r.status == "confirmed" else "error")
            for r in (await session.execute(q)).all()]


# the screens of the TV (smtrading.tv.service.SCREENS), in plain Italian
TV_SCREEN_IT = {"flow": "Fiume dei flussi", "campaign": "Campagna e portafogli",
                "health": "Salute e avvisi", "markets": "Mercati di oggi",
                "orders": "Ordini ed esecuzioni", "campaign_chart": "Andamento della campagna",
                "lab": "Sperimentatore"}


def tv_label(kind: str, screen: str | None, rotation: bool) -> str:
    if kind == "power_off":
        return "spegnimento"
    if rotation:
        return "rotazione"
    return f"schermata {TV_SCREEN_IT.get(screen or '', screen or '')}".strip()


async def _tv(session, since, until, limit) -> list[dict]:
    """What was sent to a TV: no user, no address (one label per event)."""
    q = (select(TvEvent.id, TvEvent.kind, TvEvent.screen, TvEvent.rotation, TvEvent.ok,
                TvEvent.created_at)
         .where(TvEvent.created_at > since, TvEvent.created_at <= until)
         .order_by(TvEvent.created_at, TvEvent.id).limit(limit))
    return [_event(f"tv:{r.id}", r.created_at, "tv", "portal", ["portal", "tv"],
                   [tv_label(r.kind, r.screen, r.rotation)], "ok" if r.ok else "error")
            for r in (await session.execute(q)).all()]


STORICO_READ_LABEL = "candele dallo storico"
# the kept data (storico.dati): kind -> its words on the river
STORICO_DATI_IT = {"notizie": "notizie", "macro": "dati macro", "sentimento": "dati di sentiment",
                   "previsioni": "quotazioni dei mercati di previsione", "eventi": "eventi del calendario"}


def storico_dati_label(kind: str, n: int, ok: bool) -> str:
    """«storico: 12 notizie» (a failed write: «storico: notizie non scritte»)."""
    what = STORICO_DATI_IT.get(kind, kind)
    return f"storico: {n} {what}" if ok else f"storico: {what} non scritti"
NG_SEND_ROUTE = {"barre1m": "px", "mercato": "px", "portafoglio": "db"}
NG_POSTA_IT = {"posta": "lettura della posta", "guida": "lettura della guida", "prova": "prova del collegamento"}
PC_TASK_IT = {"goals": "avviso sull'obiettivo", "protection": "compito sulle protezioni"}
PC_READ_IT = {"costs": "costi e cicli"}


def news_llm_label(mode: str, n: int, ok: bool) -> str:
    """The local model's round (`nuove`), backfill batch (`recupero`) or ripasso batch (`ripasso`) on the river."""
    if not ok:
        return "modello locale non raggiungibile"
    if mode == "ripasso":
        return f"ripasso: {n} notizie rilette"
    return f"recupero: {n} notizie classificate" if mode == "recupero" else f"classificate: {n} notizie"


def storico_label(ticks: int, bars: int) -> str:
    """«storico: 1200 prezzi, 3 candele» (a part at zero left out)."""
    parts = [f"{ticks} prezzi"] if ticks else []
    parts += [f"{bars} candele"] if bars else []
    return "storico: " + (", ".join(parts) if parts else "nessuna riga nuova")


def _pulse(p: pulses.Pulse, who: str, path: list[str], hop: str, n: int | None = None) -> dict:
    eid = ":".join(("pulse", str(p.minute), p.kind, *p.values, p.outcome))
    return {**_event(eid, p.end, p.kind, who, path, [hop],
                     "error" if p.outcome == pulses.ERROR else "ok"), "count": n if n is not None else p.n}


def _pulse_event(p: pulses.Pulse) -> dict | None:
    v = p.values
    if p.kind == pulses.CONN and len(v) == 2:
        key = connector_key(v[0])
        return {**_pulse(p, key, [key, connector_hub(v[0])], served_label(v[1])), "kind": "conn",
                "connector": v[0]}
    if p.kind == pulses.STORICO_R and v:
        return _pulse(p, "sp", ["sp", "px"], STORICO_READ_LABEL)
    if p.kind == pulses.STORICO_D and len(v) == 2:
        src = v[0] if v[0] in ("px", "ds") else "ds"
        return _pulse(p, src, [src, "sp"], storico_dati_label(v[1], p.n, p.outcome != pulses.ERROR))
    if p.kind == pulses.NG_SEND and v:
        src = NG_SEND_ROUTE.get(v[0], "db")
        return _pulse(p, src, [src, "ng"], f"invio {v[0]}")
    if p.kind == pulses.NG_POSTA and v:
        return _pulse(p, "portal", ["portal", "ng"], NG_POSTA_IT.get(v[0], "lettura dal Sestante"))
    if p.kind == pulses.PC_TASK and v:
        return _pulse(p, "sorv", ["sorv", "pc"], PC_TASK_IT.get(v[0], "compito per un agente"))
    if p.kind == pulses.PC_READ and v:
        return _pulse(p, "pc", ["pc", "db"], PC_READ_IT.get(v[0], "lettura di Paperclip"))
    if p.kind == pulses.TWIN_BARS:
        return _pulse(p, "px", ["px", "twins"], "candele chiuse per i gemelli")
    if p.kind == pulses.LAB_TRIAL_BARS:
        return _pulse(p, "px", ["px", "prove"], "candele chiuse per le prove del Laboratorio")
    if p.kind == pulses.LIQUIDITY:
        return _pulse(p, "px", ["px", "db"], "controllo mensile della liquidità")
    if p.kind == pulses.NEWS_LLM and v:
        return _pulse(p, "gpu", ["gpu", "sp"], news_llm_label(v[0], p.n, p.outcome != pulses.ERROR))
    if p.kind == pulses.TV_READ and v:
        src = "px" if v[0] == "markets" else "db"
        return _pulse(p, src, [src, "tv"], f"schermata {TV_SCREEN_IT.get(v[0], v[0])}")
    return None


def _storico_writes(rows: list[pulses.Pulse]) -> list[dict]:
    """The writes of one minute and outcome, summed: one event «storico: N prezzi, M candele», `count` its flushes."""
    groups: dict[tuple[int, str], dict[str, int]] = {}
    first: dict[tuple[int, str], pulses.Pulse] = {}
    for p in rows:
        if not p.values:
            continue
        g = groups.setdefault((p.minute, p.outcome), {})
        g[p.values[0]] = g.get(p.values[0], 0) + p.n
        first.setdefault((p.minute, p.outcome), p)
    out = []
    for key, g in groups.items():
        p = first[key]
        base = pulses.Pulse(p.minute, p.end, p.kind, (), p.outcome, 0)
        out.append(_pulse(base, "px", ["px", "sp"], storico_label(g.get("prezzi", 0), g.get("candele", 0)),
                          n=max(g.get("flush", 0), 1)))
    return out


async def _pulse_events(redis, since, until) -> list[dict]:
    """The per-minute totals of the window (`flow.pulses`) as events."""
    rows = await pulses.read(redis, since, until)
    out = [e for p in rows if p.kind != pulses.STORICO_W and (e := _pulse_event(p)) is not None]
    return out + _storico_writes([p for p in rows if p.kind == pulses.STORICO_W])


async def _storico(session, since, until, limit) -> list[dict]:
    """The «storico» days sent to Sestante (smtrading.storico.neurograph): Storico prezzi → Sestante, the last
    attempt of each day."""
    q = (select(StoricoSend.tipo, StoricoSend.giorno, StoricoSend.version, StoricoSend.status,
                StoricoSend.sent_at)
         .where(StoricoSend.sent_at > since, StoricoSend.sent_at <= until)
         .order_by(StoricoSend.sent_at, StoricoSend.tipo).limit(limit))
    return [_event(f"storico:{r.tipo}:{r.giorno.isoformat()}:{r.version}", r.sent_at, "export", "sp",
                   ["sp", "ng"], [f"storico {r.tipo}"], "ok" if r.status == "confirmed" else "error")
            for r in (await session.execute(q)).all()]


def lab_night_route(status: str, ref: str) -> tuple[list[str], list[str], str]:
    """(path, hops, outcome) of a lab night (lab.nightly statuses)."""
    if status == "gabbia_ferma":
        return ["sp", "gabbia"], [f"gabbia ferma {ref}"], "error"
    if status == "ok":
        return ["sp", "gabbia", "db"], ["dati della notte", f"segnali {ref}"], "ok"
    return ["sp", "gabbia", "db"], ["dati della notte", f"codice in errore {ref}"], "error"


def lab_run_route(kind: str | None, ref: str, failed: bool) -> tuple[list[str], list[str], str]:
    """(path, hops, outcome) of a finished lab run (development or final)."""
    what = "prova finale" if kind == "holdout" else "prova"
    return (["sp", "gabbia", "db"], ["dati della prova", f"{what} {ref}"],
            "error" if failed else "ok")


async def _lab(session, since, until, limit) -> list[dict]:
    """The Laboratorio's cage: each night of a lab strategy (lab_nights, by created_at) and
    each lab run when it ended (backtests of strategy lab, by finished_at)."""
    out = []
    q = (select(LabNight.ref, LabNight.day, LabNight.status, LabNight.created_at)
         .where(LabNight.created_at > since, LabNight.created_at <= until)
         .order_by(LabNight.created_at, LabNight.ref).limit(limit))
    for r in (await session.execute(q)).all():
        path, hops, outcome = lab_night_route(r.status, r.ref)
        out.append(_event(f"labnight:{r.ref}:{r.day.isoformat()}", r.created_at, "lab", "gabbia",
                          path, hops, outcome))
    q = (select(Backtest.id, Backtest.params, Backtest.status, Backtest.finished_at)
         .where(Backtest.strategy == "lab", Backtest.finished_at > since,
                Backtest.finished_at <= until)
         .order_by(Backtest.finished_at, Backtest.id).limit(limit))
    for r in (await session.execute(q)).all():
        params = r.params or {}
        path, hops, outcome = lab_run_route(params.get("kind"), str(params.get("lab_ref") or "LAB"),
                                            r.status == BacktestStatus.failed)
        out.append(_event(f"labrun:{r.id}", r.finished_at, "lab", "gabbia", path, hops, outcome))
    return out


_SOURCES = (_mcp, _orders_sent, _orders_rejected, _fills, _auto, _twins, _lab_prove, _wakes, _telegram,
            _portal, _exports, _storico, _tv, _lab)


def _key(e: dict) -> tuple:
    return (e["ts"], e["id"])


async def collect_window(session: AsyncSession, *, since: datetime, until: datetime,
                         limit: int, strict: bool = False, redis=None,
                         pulse_limit: int | None = None) -> tuple[list[dict], bool]:
    """(events, truncated): the database's events with `since < ts <= until` (MCP calls: also those
    written after `since`, unless `strict`), the `limit` oldest, and with `redis` the per-minute
    totals of the window, the `pulse_limit` oldest (default `limit`: a budget of their own, so they
    never push the database's events out). When either part is cut, both stop at the earlier cut,
    so a cursor at the last event loses nothing. Sorted by (ts, id)."""
    db: list[dict] = []
    for source in _SOURCES:
        if source is _mcp:
            db += await _mcp(session, since, until, limit, strict=strict)
        else:
            db += await source(session, since, until, limit)
    db.sort(key=_key)
    pl = limit if pulse_limit is None else pulse_limit
    totals = sorted(await _pulse_events(redis, since, until), key=_key) if redis is not None else []
    cuts = [part[n - 1] for part, n in ((db, limit), (totals, pl)) if len(part) > n > 0]
    db, totals = db[:limit], totals[:pl]
    events = sorted(db + totals, key=_key)
    if cuts:
        cut = min(_key(e) for e in cuts)
        events = [e for e in events if _key(e) <= cut]
    return events, bool(cuts) or len(db) >= limit


async def collect_events(session: AsyncSession, *, since: datetime, until: datetime,
                         limit: int, strict: bool = False, redis=None) -> list[dict]:
    """`collect_window`'s events."""
    events, _ = await collect_window(session, since=since, until=until, limit=limit, strict=strict,
                                     redis=redis)
    return events


async def flow_events(session: AsyncSession, *, after: datetime | None, limit: int,
                      now: datetime, redis=None) -> list[dict]:
    """The events after the time cursor `after` (re-reading OVERLAP before it), or of the
    last FIRST_WINDOW without a cursor; at most `limit`, oldest first."""
    since = after - OVERLAP if after is not None else now - FIRST_WINDOW
    return await collect_events(session, since=since, until=now, limit=limit, redis=redis)


# -- replay («moviola») -------------------------------------------------------------------

REPLAY_MAX = timedelta(hours=24)
_TICK = timedelta(microseconds=1)
# events at the cursor's own time already returned, re-read with each page: a margin so
# a page is never filled by them alone
REPLAY_SLACK = 100


def encode_cursor(ts: datetime, event_id: str) -> str:
    """The opaque cursor of a replay page: the (ts, id) of its last event."""
    return f"{ts.isoformat()}|{event_id}"


def decode_cursor(raw: str) -> tuple[datetime, str]:
    ts_raw, sep, event_id = (raw or "").partition("|")
    if not sep or not event_id:
        raise ValueError("bad cursor")
    ts = datetime.fromisoformat(ts_raw.replace(" ", "+"))
    if ts.tzinfo is None:
        raise ValueError("bad cursor")
    return ts, event_id


async def replay_events(session: AsyncSession, *, since: datetime, until: datetime,
                        limit: int, cursor: tuple[datetime, str] | None, redis=None
                        ) -> tuple[list[dict], tuple[datetime, str] | None]:
    """One page of the closed window `since <= ts <= until` (the call's start for MCP
    calls), oldest first, after `cursor` (the (ts, id) of the previous page's last event).
    Returns the page and the next cursor (None: the window is done)."""
    lo = cursor[0] if cursor is not None else since
    events = await collect_events(session, since=max(lo, since) - _TICK, until=until,
                                  limit=limit + 1 + REPLAY_SLACK, strict=True,
                                  redis=redis)
    if cursor is not None:
        events = [e for e in events if (e["ts"], e["id"]) > cursor]
    page = events[:limit]
    more = len(events) > limit
    return page, ((page[-1]["ts"], page[-1]["id"]) if more and page else None)
