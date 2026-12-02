"""Real flow events of the «Fiume dei flussi», translated from records that already exist.

Read only: one bounded query per source, nothing written, nothing published.

    mcp_audit_log    an agent's call      agent → Paperclip → MCP → <dest> (→ MCP → Paperclip)
    orders           sent to a broker     Motore → BrokerSync → <broker>      (broker_sent_at)
    orders           rejected             Motore → BrokerSync → <broker>, or MCP → Motore
    fills            executed             <broker> → BrokerSync → Motore, or Motore → Simulato
    auto_trades      an automatic entry   Prezzi → Regole automatiche → Motore (trigger_at)
    orders           a twin's order       Database → Gemelli senza agenti → Motore
                                          (created_at; source «gemello», smtrading.twins)
    intraday_triggers  a day signal       Prezzi → Sveglia in giornata → Paperclip (a task
                                          to the Portfolio Manager) or → Telegram (no
                                          agent); a skipped one stops at the Sveglia
    telegram_outbox  a system message     Motore → Telegram (sent; agents' messages are
                                          already their `send_telegram` call)
    neurograph_exports  the nightly export  Database → Neurograph («esportazione <tipo>»,
                                          the last attempt of each file)
    storico_sends    a «storico» day    Storico prezzi → Neurograph («storico <tipo>», the
                                          last attempt of each day)
    tv_events        a screen sent to a TV  Database → Schermo TV («schermata <nome>»,
                                          «rotazione», «spegnimento»)
    flow:served      a connector's call   <connector> → Prezzi or → Fonti dati («prezzi»,
    (Redis stream)                        «barre», «lettura», …; marketdata.served: the
                                          router's provider calls and the data-source
                                          reads; read only when the caller passes redis)

Orders, fills and automatic trades only of the portfolios counted in the totals or flagged
`neurograph_export` (`neurograph_portfolio_ids`, the same as the Neurograph export: hidden
test and archived portfolios left out); the agents' MCP
calls always (they are real traffic, also on a test portfolio). Of a call's parameters
only the symbol (`symbol`, or the first of `symbols`) leaves the database.

Event ids are stable (`mcp:<id>`, `order:<id>:sent`, `order:<id>:rejected`, `fill:<id>`,
`twin:<id>`, `wake:<id>`, `tg:<id>`, `auto:<id>`, `export:<tipo>:<giorno>:<versione>`,
`storico:<tipo>:<giorno>:<versione>`, `tv:<id>`,
`conn:<stream id>`): the page polls with a time cursor and drops the ids it has seen.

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
from smtrading.brokers.models import BrokerLink
from smtrading.engine.models import Fill, Order, OrderStatus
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
from smtrading.marketdata import served
from smtrading.neurograph.models import NeurographExport
from smtrading.portfolios.models import neurograph_portfolio_ids
from smtrading.storico.models import StoricoSend
from smtrading.telegram.models import OutboxStatus, TelegramOutbox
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


async def _orders_sent(session, since, until, limit) -> list[dict]:
    q = (select(Order.id, Order.symbol, Order.broker_sent_at, BrokerLink.kind)
         .join(BrokerLink, BrokerLink.id == Order.broker_link_id)
         .where(Order.broker_sent_at > since, Order.broker_sent_at <= until,
                Order.portfolio_id.in_(neurograph_portfolio_ids()))
         .order_by(Order.broker_sent_at, Order.id).limit(limit))
    return [_event(f"order:{r.id}:sent", r.broker_sent_at, "order_sent", "eng",
                   ["eng", "sync", broker_key(r.kind)], ["invio", f"ordine {r.symbol}"],
                   symbol=r.symbol)
            for r in (await session.execute(q)).all()]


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
                Order.portfolio_id.in_(neurograph_portfolio_ids()))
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
                Fill.portfolio_id.in_(neurograph_portfolio_ids()))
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
                AutoTrade.portfolio_id.in_(neurograph_portfolio_ids()))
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
                Order.portfolio_id.in_(neurograph_portfolio_ids()))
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


# why a trigger woke nobody (intraday.models outcomes), in plain Italian
WAKE_SKIPPED_IT = {"capped": "oltre il tetto di sveglie", "issue_open": "compito già aperto",
                   "no_agent": "nessun agente", "late": "in ritardo", "pending": "in corso"}


async def _wakes(session, since, until, limit) -> list[dict]:
    """The day signals of the exported portfolios (`intraday_triggers`, by created_at)."""
    q = (select(IntradayTrigger.id, IntradayTrigger.symbol, IntradayTrigger.rule,
                IntradayTrigger.outcome, IntradayTrigger.created_at)
         .where(IntradayTrigger.created_at > since, IntradayTrigger.created_at <= until,
                IntradayTrigger.portfolio_id.in_(neurograph_portfolio_ids()))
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


async def _telegram(session, since, until, limit) -> list[dict]:
    q = (select(TelegramOutbox.id, TelegramOutbox.category, TelegramOutbox.sent_at)
         .where(TelegramOutbox.status == OutboxStatus.sent,
                ~TelegramOutbox.source.like("agent:%"),
                TelegramOutbox.sent_at > since, TelegramOutbox.sent_at <= until)
         .order_by(TelegramOutbox.sent_at, TelegramOutbox.id).limit(limit))
    out = []
    for r in (await session.execute(q)).all():
        src = "twins" if r.category == TWINS_CATEGORY else "eng"  # the twins' recap
        out.append(_event(f"tg:{r.id}", r.sent_at, "telegram", src, [src, "tg"],
                          [TELEGRAM_CATEGORY_IT.get(r.category, r.category)]))
    return out


async def _exports(session, since, until, limit) -> list[dict]:
    """The nightly export's files to Neurograph: a file sent again (a retry) keeps its id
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
                "orders": "Ordini ed esecuzioni", "campaign_chart": "Andamento della campagna"}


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
    return [_event(f"tv:{r.id}", r.created_at, "tv", "db", ["db", "tv"],
                   [tv_label(r.kind, r.screen, r.rotation)], "ok" if r.ok else "error")
            for r in (await session.execute(q)).all()]


async def _served(redis, since, until, limit) -> list[dict]:
    """The connectors' real calls (`marketdata.served`): connector → its hub."""
    out = []
    for r in await served.read(redis, since, until, limit):
        key = connector_key(r.connector)
        out.append({**_event(f"conn:{r.id}", r.ts, "conn", key,
                             [key, connector_hub(r.connector)], [served_label(r.what)],
                             "error" if r.outcome == served.ERROR else "ok"),
                    "connector": r.connector})
    return out


async def _storico(session, since, until, limit) -> list[dict]:
    """The «storico» days sent to Neurograph (smtrading.storico.neurograph): Storico prezzi → Neurograph, the last
    attempt of each day."""
    q = (select(StoricoSend.tipo, StoricoSend.giorno, StoricoSend.version, StoricoSend.status,
                StoricoSend.sent_at)
         .where(StoricoSend.sent_at > since, StoricoSend.sent_at <= until)
         .order_by(StoricoSend.sent_at, StoricoSend.tipo).limit(limit))
    return [_event(f"storico:{r.tipo}:{r.giorno.isoformat()}:{r.version}", r.sent_at, "export", "sp",
                   ["sp", "ng"], [f"storico {r.tipo}"], "ok" if r.status == "confirmed" else "error")
            for r in (await session.execute(q)).all()]


_SOURCES = (_mcp, _orders_sent, _orders_rejected, _fills, _auto, _twins, _wakes, _telegram,
            _exports, _storico, _tv)


async def collect_events(session: AsyncSession, *, since: datetime, until: datetime,
                         limit: int, strict: bool = False, redis=None) -> list[dict]:
    """The events with `since < ts <= until` (MCP calls: also those written after `since`,
    unless `strict`), the `limit` oldest, sorted by (ts, id); with `redis`, also the
    connectors' calls."""
    events: list[dict] = []
    if redis is not None:
        events += await _served(redis, since, until, limit)
    for source in _SOURCES:
        if source is _mcp:
            events += await _mcp(session, since, until, limit, strict=strict)
        else:
            events += await source(session, since, until, limit)
    events.sort(key=lambda e: (e["ts"], e["id"]))
    return events[:limit]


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
