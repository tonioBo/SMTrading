"""The data of the TV screens, from the modules the portal pages already use (no new
numbers), and only what that user sees in the portal: the «Fiume dei flussi» (admins
only, like its page), the campaign and portfolios (Roadmap live numbers, equity
snapshots, positions with their stop, the last fills: every user), the health («Salute
del sistema» sections and the sentinel's alerts for every user; the river's node health
for admins). No secret, no free text of an alert: titles and times only.

    flow_screen      {screen, now, window, map, summary, health, events, cursor, agents}:
                      the portal page's river (`flow.live`)
    campaign_screen  {screen, now, campaign, equity, goal, portfolios, positions, fills,
                      notes}
    health_screen    {screen, now, status, checked_at, sections, nodes, alerts}
    markets_screen   {screen, now, open, closed_note, last_close_at, as_of, stale, indices,
                      followed, sectors, notes}: «Mercati di oggi», from the Markets page's
                      «Mercati oggi» snapshot and sector map (shared Redis caches)
    orders_screen    {screen, now, day, today, decisions, orders, fills, notes}: the day's
                      decisions of the agents (confidence, expected result, short reason)
                      with their orders, the orders and fills; with nothing today, the
                      previous day that has some
    campaign_chart_screen {screen, now, campaign, days, total, portfolios, goal, equity,
                      notes}: the total value day by day towards the goal, each portfolio
                      (with `twin`: its twin without agents, day by day, value and
                      change since the start beside the original's; never in `total`)
                      and `start_eur` (its value at the campaign start: the last before
                      it); `start_at`/`end_at` the campaign's local midnights, `day_ends`
                      the instant of each day's value (its end; now for today), `flows`
                      its deposits and withdrawals after its first point ([{ts, eur}], as
                      `equity-history`: the real accounts' gain is net of them): the TV
                      draws the gain in EUR since the start against the goal's pace, as
                      the dashboard «Andamento»
    lab_screen        «Sperimentatore»: in `tv.lab_screen` (the Laboratorio at a glance)

The campaign goal of both campaign screens (net of the period's deposits and withdrawals:
`flows_eur`, `change_eur`, `goals.progress`) also carries `expected_eur`: for a min goal
the expected gain in EUR from its start today (`performance.history.goal_pace`: capital
at work x target x elapsed business time, the pace of the Goals page), else null; the chart's goal also
`elapsed_pct`, the whole `pace` ([{ts, eur}]) and `period_start`/`period_end` as the
instants of its local midnights.

Every portfolio scope is `shown_portfolio_ids`: the portfolios counted in the totals and
the real-money ones (owner 08/12: shown like the others, each item `real: true`, never
summed: the chart's `total` and the campaign's values leave them out); hidden test,
twin, Laboratorio and archived portfolios left out. The three new screens are the same for every user: cached
in-process (`*_TTL_S`), every TV polls them.
"""

import logging
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.activity.models import Decision
from smtrading.admin.system_health import system_health
from smtrading.agents.models import Agent, AgentPortfolio
from smtrading.campaigns.models import Campaign
from smtrading.common.config import get_settings
from smtrading.engine.models import OPEN_STATUSES, Fill, Order, OrderSide, OrderType
from smtrading.flow.agents import flow_agents
from smtrading.flow.cache import TtlCache
from smtrading.flow.events import LIMIT_DEFAULT, flow_events
from smtrading.flow.exchanges import flow_exchanges
from smtrading.flow.health import flow_health
from smtrading.flow.live import agent_states, live_map, live_window, paperclip_pulses
from smtrading.flow.map import flow_map
from smtrading.flow.summary import Window, flow_summary
from smtrading.goals.periods import Period, elapsed_pct
from smtrading.goals.progress import local_midnight
from smtrading.neurograph.export import day_bounds
from smtrading.options.display import contracts_of, option_label
from smtrading.options.models import OptionContract
from smtrading.performance.history import goal_pace, portfolio_flows
from smtrading.portfolios.models import Portfolio, real_money_portfolio_ids, shown_portfolio_ids
from smtrading.positions.models import Position, holds_a_lot
from smtrading.risk.models import EquitySnapshot, SnapshotKind
from smtrading.roadmap.service import live_numbers, load_roadmap
from smtrading.sentinel import engine as sentinel_engine
from smtrading.twins.compare import comparison

log = logging.getLogger(__name__)

# the summary window when the screen asks none (the app installed before 04/12 draws 5
# minutes); the screen asks the portal page's default, 1
FLOW_WINDOW = 5
FLOW_EVENTS_LIMIT = LIMIT_DEFAULT  # the portal page's read
FLOW_AGENTS_TTL_S = 30  # the portal page reads the agents every 30 s
FILLS_MAX = 10
POSITIONS_MAX = 40
ALERTS_MAX = 10
HEALTH_TTL_S = 15
# the tiles of «Salute e avvisi» (2 columns): «lab» is the Laboratorio, the Sperimentatore's cage
HEALTH_SECTIONS = ("services", "providers", "quotes", "paperclip", "telegram", "mcp",
                   "backup", "lab")
STOP_TYPES = (OrderType.stop, OrderType.stop_limit, OrderType.trailing_stop)
_PCT = Decimal("0.01")
_health_cache = TtlCache(HEALTH_TTL_S)
_agents_cache = TtlCache(FLOW_AGENTS_TTL_S)


async def _campaign_name(session: AsyncSession, c: dict) -> str | None:
    """The name of the active campaign of the roadmap's dates, as the «Campagne» page shows it (04/12: the TV said
    «Campagna di dicembre», the roadmap's label, the portal «Campagna dicembre 2026»); the roadmap's without one."""
    name = await session.scalar(
        select(Campaign.name).where(Campaign.status == "attiva",
                                    Campaign.start_date == date.fromisoformat(c["start"]),
                                    Campaign.end_date == date.fromisoformat(c["end"]))
        .order_by(Campaign.created_at).limit(1))
    return name or c.get("name")


def _zone() -> ZoneInfo:
    return ZoneInfo(get_settings().tz)


# -- Fiume dei flussi --------------------------------------------------------------------


async def flow_screen(session: AsyncSession, redis, *, after: datetime | None,
                      now: datetime, window: Window = FLOW_WINDOW) -> dict[str, Any]:
    """The portal page's river (`flow.live`, the same recipe): the map with the agent ↔
    agent links, the summary of `window` with the exchanges between agents, the database's
    events since `after` and, beside them, the Paperclip runs and exchanges between agents
    of the last 15 minutes (the screen drops the ids it has seen), the agents' states."""
    events = await flow_events(session, after=after, limit=FLOW_EVENTS_LIMIT, now=now,
                               redis=redis)
    latest = max((e["ts"] for e in events), default=None)
    if after is not None and (latest is None or latest < after):
        latest = after
    agents = await _agents_cache.get("agents", lambda: flow_agents(session))
    exchanges = await flow_exchanges(session)  # cached in flow.exchanges
    pulses = paperclip_pulses(agents, exchanges, now)
    return {
        "screen": "flow", "now": now, "window": window,
        "map": await live_map(session),
        "summary": await live_window(flow_summary, session, redis, window, now),
        "health": await flow_health(session, redis),
        "events": sorted([*events, *pulses], key=lambda e: (e["ts"], e["id"])),
        "cursor": latest or now,  # the database's events only: Paperclip's come again
        "agents": agent_states(agents),
    }


# -- Campagna e portafogli ---------------------------------------------------------------


async def _portfolios(session: AsyncSession, now: datetime, today: date) -> list[dict]:
    rows = (await session.execute(
        select(Portfolio.id, Portfolio.name, Portfolio.code)
        .where(Portfolio.id.in_(shown_portfolio_ids())).order_by(Portfolio.name))).all()
    if not rows:
        return []
    ids = [r.id for r in rows]
    real = set(await session.scalars(real_money_portfolio_ids()))
    latest = {pid: (eq, ts) for pid, eq, ts in (await session.execute(
        select(EquitySnapshot.portfolio_id, EquitySnapshot.equity_eur, EquitySnapshot.ts)
        .ext(distinct_on(EquitySnapshot.portfolio_id))
        .where(EquitySnapshot.portfolio_id.in_(ids), EquitySnapshot.ts <= now)
        .order_by(EquitySnapshot.portfolio_id, EquitySnapshot.ts.desc(),
                  EquitySnapshot.id.desc()))).all()}
    opens = dict((await session.execute(
        select(EquitySnapshot.portfolio_id, EquitySnapshot.equity_eur)
        .where(EquitySnapshot.portfolio_id.in_(ids),
               EquitySnapshot.kind == SnapshotKind.day_open,
               EquitySnapshot.local_date == today))).all())
    out = []
    for r in rows:
        equity, ts = latest.get(r.id, (None, None))
        base = opens.get(r.id)
        change = (equity - base) if equity is not None and base is not None else None
        pct = ((change / base) * 100).quantize(_PCT) if change is not None and base else None
        out.append({"id": str(r.id), "name": r.name, "code": r.code, "real": r.id in real,
                    "equity_eur": equity.quantize(_PCT) if equity is not None else None,
                    "day_change_eur": change.quantize(_PCT) if change is not None else None,
                    "day_change_pct": pct, "as_of": ts})
    return out


async def _positions(session: AsyncSession) -> list[dict]:
    rows = (await session.execute(
        select(Position.portfolio_id, Portfolio.name, Position.symbol, Position.qty,
               Position.avg_price, Position.opened_at)
        .join(Portfolio, Portfolio.id == Position.portfolio_id)
        .where(Position.portfolio_id.in_(shown_portfolio_ids()), holds_a_lot())
        .order_by(Portfolio.name, Position.symbol).limit(POSITIONS_MAX))).all()
    if not rows:
        return []
    real = set(await session.scalars(real_money_portfolio_ids()))
    stops = (await session.execute(
        select(Order.portfolio_id, Order.symbol, Order.side, Order.type, Order.stop_price,
               Order.trail_pct, Order.created_at)
        .where(Order.portfolio_id.in_({r.portfolio_id for r in rows}),
               Order.type.in_(STOP_TYPES), Order.status.in_(OPEN_STATUSES))
        .order_by(Order.created_at.desc()))).all()
    stop_of: dict[tuple, Any] = {}
    for s in stops:
        stop_of.setdefault((s.portfolio_id, s.symbol, s.side), s)
    contracts = {c.symbol: c for c in await session.scalars(
        select(OptionContract).where(OptionContract.symbol.in_({r.symbol for r in rows})))}
    out = []
    for r in rows:
        side = OrderSide.sell if r.qty > 0 else OrderSide.buy  # the closing side
        s = stop_of.get((r.portfolio_id, r.symbol, side))
        row = {"portfolio": r.name, "real": r.portfolio_id in real,
               "symbol": r.symbol, "qty": r.qty, "avg_price": r.avg_price, "opened_at": r.opened_at,
               "stop_price": s.stop_price if s is not None else None,
               "stop_type": str(s.type) if s is not None else None,
               "trail_pct": s.trail_pct if s is not None else None}
        if r.symbol in contracts:  # an option: «2 contr. AAPL call 150 · 17/01»
            row["label"] = option_label(contracts[r.symbol], r.qty)
            row["contracts"] = contracts_of(r.qty)
        out.append(row)
    return out


async def _fills(session: AsyncSession) -> list[dict]:
    rows = (await session.execute(
        select(Fill.symbol, Fill.side, Fill.qty, Fill.price, Fill.created_at, Portfolio.name,
               Fill.portfolio_id)
        .join(Portfolio, Portfolio.id == Fill.portfolio_id)
        .where(Fill.portfolio_id.in_(shown_portfolio_ids()))
        .order_by(Fill.created_at.desc()).limit(FILLS_MAX))).all()
    real = set(await session.scalars(real_money_portfolio_ids())) if rows else set()
    return [{"portfolio": r.name, "real": r.portfolio_id in real, "symbol": r.symbol, "side": str(r.side), "qty": r.qty,
             "price": r.price, "at": r.created_at} for r in rows]


def _pace(goal: dict | None, kind: str | None, now: datetime,
          zone: ZoneInfo) -> list[dict[str, Any]]:
    """The campaign goal's expected gain in EUR from its start, [{ts, eur}] (a min goal
    with a start value; else empty)."""
    if goal is None or kind != "min" or goal.get("start_eur") is None:
        return []
    # on the capital at work (start + deposits), as the goal's pct (`goals.progress`)
    capital = goal.get("capital_eur")
    if capital is None and goal.get("flows_eur") is None:
        capital = goal["start_eur"]
    if capital is None:
        return []
    period = Period(goal["period_start"], goal["period_end"])
    return goal_pace(period, capital, goal["target_pct"], now, zone)


def _expected_today(pace: list[dict[str, Any]]) -> Decimal | None:
    return pace[-1]["eur"] if pace else None


async def campaign_screen(session: AsyncSession, *, now: datetime,
                          qs: Any = None) -> dict[str, Any]:
    zone = _zone()
    data = load_roadmap()
    live = await live_numbers(session, data, now, zone, qs)
    c = data["campaign"]
    goal = live["goal"]
    if goal is not None:
        goal = {**goal, "expected_eur": _expected_today(
            _pace(goal, c["goal"].get("kind", "min"), now, zone))}
    return {
        "screen": "campaign", "now": now,
        "campaign": {"name": await _campaign_name(session, c), **live["campaign"]},
        "equity": live["equity"], "goal": goal,
        "portfolios": await _portfolios(session, now, now.astimezone(zone).date()),
        "positions": await _positions(session),
        "fills": await _fills(session),
        "notes": live["notes"],
    }


# -- Salute e avvisi ---------------------------------------------------------------------


def _alerts(sentinel: dict[str, Any], state_history: list[dict]) -> dict[str, Any]:
    open_ = [{"title": o.get("title"), "label": o.get("label"), "level": o.get("level"),
              "since": o.get("since")} for o in (sentinel.get("open") or [])][:ALERTS_MAX]
    recent = [{"label": sentinel_engine.KIND_LABELS.get(h.get("kind") or "", h.get("kind")),
               "at": h.get("at")}
              for h in sorted(state_history, key=lambda h: h.get("at") or "",
                              reverse=True)][:ALERTS_MAX]
    return {"on": sentinel.get("on"), "open": open_, "recent": recent}


async def _system(session: AsyncSession, redis, now: datetime) -> dict[str, Any]:
    from smtrading.sentinel import settings as sentinel_settings

    health = await system_health(session, redis, now=now)
    try:
        history = (await sentinel_settings.load_state(session)).get("history") or []
    except Exception:  # noqa: BLE001
        await session.rollback()
        history = []
    return {"health": health, "history": history}


async def system_health_cached(session: AsyncSession, redis, now: datetime) -> dict:
    """{health, history}: «Salute del sistema» and the sentinel's history, cached
    HEALTH_TTL_S (every TV polls)."""
    return await _health_cache.get("system", lambda: _system(session, redis, now))


async def health_screen(session: AsyncSession, redis, *, now: datetime,
                        with_nodes: bool) -> dict[str, Any]:
    sysh = await system_health_cached(session, redis, now)
    health = sysh["health"]
    sections = [{"key": k, "label": s.get("label"), "status": s.get("status"),
                 "summary": s.get("summary")}
                for k in HEALTH_SECTIONS if (s := health["sections"].get(k))]
    nodes: list[dict] = []
    if with_nodes:
        fmap = await flow_map(session)
        fh = await flow_health(session, redis)
        for n in fmap["nodes"]:
            h = fh["nodes"].get(n["key"]) or {}
            nodes.append({"key": n["key"], "label": n["label"], "kind": n["kind"],
                          "state": h.get("state"), "reason": h.get("reason")})
    return {"screen": "health", "now": now, "status": health["status"],
            "checked_at": health["checked_at"], "sections": sections, "nodes": nodes,
            "alerts": _alerts(health.get("sentinel") or {}, sysh["history"])}


# -- Mercati di oggi ---------------------------------------------------------------------

MARKETS_TTL_S = 30
SECTOR_UNIVERSE = "SP500"  # the map of the Markets page's default universe
FOLLOWED_UNIVERSE = "MINE"  # held and watched instruments
FOLLOWED_MAX = 24
SECTOR_TILES_MAX = 12  # 3 rows of 4 on the TV: a larger taxonomy never overflows the screen
_markets_cache = TtlCache(MARKETS_TTL_S)


def _local_day(raw: Any, zone: ZoneInfo) -> str | None:
    try:
        t = raw if isinstance(raw, datetime) else datetime.fromisoformat(str(raw))
    except (TypeError, ValueError):
        return None
    return t.astimezone(zone).strftime("%d/%m")


def markets_body(overview: dict, sectors: dict | None, followed: dict | None, *,
                 now: datetime, zone: ZoneInfo) -> dict[str, Any]:
    """The screen from the snapshots: open when a market of the bar other than crypto
    (always open) is open; else the values are the last close, said in `closed_note`."""
    items = overview.get("items") or []
    stock = [i for i in items if i.get("market") != "CRYPTO"]
    is_open = any(i.get("is_open") for i in stock)
    last = max((i["ts"] for i in stock if i.get("ts")), default=None)
    closed_note = None
    if not is_open:
        day = _local_day(last, zone) if last else None
        closed_note = ("Mercati chiusi: valori dell'ultima chiusura"
                       + (f" del {day}" if day else ""))
    notes: list[str] = []
    if overview.get("error"):
        notes.append("Indici non disponibili in questo momento.")
    elif overview.get("stale"):
        notes.append("Indici non aggiornati: ultimi valori ricevuti.")
    indices = [{"code": i.get("code"), "label": i.get("label"), "group": i.get("group"),
                "value": i.get("value"), "change_pct": i.get("change_pct"),
                "unit": i.get("unit"), "decimals": i.get("decimals"),
                "is_open": i.get("is_open"), "ts": i.get("ts")} for i in items]
    rows = [m for t in (followed or {}).get("sectors") or [] for m in t.get("members") or []]
    rows.sort(key=lambda m: (-Decimal(str(m.get("change_pct") or 0)), m.get("symbol") or ""))
    follow = [{"symbol": m.get("symbol"), "name": m.get("name"), "last": m.get("last"),
               "currency": m.get("currency"), "change_pct": m.get("change_pct")}
              for m in rows[:FOLLOWED_MAX]]
    if followed is None:
        notes.append("Titoli seguiti non disponibili in questo momento.")
    tiles = None
    if sectors is None:
        notes.append("Mappa dei settori non disponibile in questo momento.")
    else:
        tiles = {"universe": sectors.get("universe"), "label": sectors.get("label"),
                 "as_of": sectors.get("as_of"), "covered": sectors.get("covered"),
                 "total": sectors.get("total"),
                 "tiles": [{k: t.get(k) for k in ("sector", "count", "avg_change_pct", "up",
                                                   "down")}
                           for t in (sectors.get("sectors") or [])[:SECTOR_TILES_MAX]]}
    return {"screen": "markets", "now": now, "open": is_open, "closed_note": closed_note,
            "last_close_at": None if is_open else last, "as_of": overview.get("as_of"),
            "stale": bool(overview.get("stale") or overview.get("error")),
            "indices": indices, "followed": follow,
            # a large sector lists its best and worst members only: its count is the total
            "followed_more": max(0, max(len(rows), sum(int(t.get("count") or 0) for t in
                                     (followed or {}).get("sectors") or [])) - FOLLOWED_MAX),
            "sectors": tiles,
            "notes": notes}


async def _snapshot_or_none(session, redis, router, universe: str) -> dict | None:
    from smtrading.admin.routes_explore import universe_snapshot

    try:
        return await universe_snapshot(router, session, redis, universe)
    except Exception:
        log.info("tv markets: %s snapshot unavailable", universe, exc_info=True)
        await session.rollback()
        return None


async def markets_screen(session: AsyncSession, redis, overview_service, router, *,
                         now: datetime) -> dict[str, Any]:
    async def build() -> dict[str, Any]:
        overview = await overview_service.snapshot()
        sectors = await _snapshot_or_none(session, redis, router, SECTOR_UNIVERSE)
        followed = await _snapshot_or_none(session, redis, router, FOLLOWED_UNIVERSE)
        return markets_body(overview, sectors, followed, now=now, zone=_zone())

    return await _markets_cache.get("markets", build)


# -- Ordini ed esecuzioni ----------------------------------------------------------------

ORDERS_TTL_S = 10
DECISIONS_MAX = 12
ORDERS_MAX = 20
DAY_FILLS_MAX = 12
REASON_MAX = 160
_orders_cache = TtlCache(ORDERS_TTL_S)
KIND_IT = {"proposal": "proposta", "approval": "approvazione", "veto": "veto",
           "allocation": "allocazione", "strategy": "strategia", "risk_rule": "regola di rischio",
           "other": "decisione", "lesson": "lezione", "team_rule": "regola del team"}
SIDE_IT = {"buy": "acquisto", "sell": "vendita"}
STATUS_IT = {"new": "nuovo", "held": "in attesa dell'ingresso", "queued": "in coda",
             "pending": "attivo", "triggered": "scattato", "partially_filled": "eseguito in parte",
             "filled": "eseguito", "canceled": "annullato", "rejected": "rifiutato",
             "expired": "scaduto"}


def _decision_scope():
    """Decisions on a portfolio shown (in the totals or real money), or general ones of
    an agent linked to one."""
    linked = exists().where(AgentPortfolio.agent_id == Decision.agent_id,
                            AgentPortfolio.portfolio_id.in_(shown_portfolio_ids()))
    return or_(Decision.portfolio_id.in_(shown_portfolio_ids()),
               and_(Decision.portfolio_id.is_(None), linked))


def _short(text: str | None) -> str | None:
    if not text:
        return None
    text = " ".join(text.split())
    return text if len(text) <= REASON_MAX else text[:REASON_MAX - 1].rstrip() + "…"


async def _latest_before(session: AsyncSession, start: datetime) -> datetime | None:
    d = await session.scalar(select(func.max(Decision.created_at))
                             .where(Decision.created_at < start, _decision_scope()))
    o = await session.scalar(select(func.max(Order.created_at))
                             .where(Order.created_at < start,
                                    Order.portfolio_id.in_(shown_portfolio_ids())))
    return max((t for t in (d, o) if t is not None), default=None)


async def _has_any(session: AsyncSession, start: datetime, end: datetime) -> bool:
    d = await session.scalar(select(Decision.id).where(
        Decision.created_at >= start, Decision.created_at < end, _decision_scope()).limit(1))
    if d is not None:
        return True
    o = await session.scalar(select(Order.id).where(
        Order.created_at >= start, Order.created_at < end,
        Order.portfolio_id.in_(shown_portfolio_ids())).limit(1))
    return o is not None


def _order_dto(o: Order, portfolio: str | None, real: set | frozenset = frozenset()
               ) -> dict[str, Any]:
    side, status = str(o.side), str(o.status)
    return {"id": str(o.id), "at": o.created_at, "portfolio": portfolio,
            "real": o.portfolio_id in real, "symbol": o.symbol,
            "side": side, "side_label": SIDE_IT.get(side, side), "type": str(o.type),
            "qty": o.qty, "notional": o.notional, "limit_price": o.limit_price,
            "stop_price": o.stop_price, "status": status,
            "status_label": STATUS_IT.get(status, status), "filled_qty": o.filled_qty,
            "avg_fill_price": o.avg_fill_price, "role": o.role, "decision_id": o.decision_id,
            **_order_contracts(o)}


def _order_contracts(o: Order) -> dict[str, Any]:
    """An option order's qty in contracts (spec opzioni §3); nothing for another order."""
    from smtrading.options.occ import OPTION_MULTIPLIER, is_occ

    if o.qty is None or not is_occ(o.symbol):
        return {}
    return {"contracts": int(o.qty / OPTION_MULTIPLIER)}


def _expected(e: Any) -> dict | None:
    if not isinstance(e, dict):
        return None
    return {"return_pct": e.get("return_pct"), "horizon_days": e.get("horizon_days")}


async def _orders_body(session: AsyncSession, now: datetime) -> dict[str, Any]:
    tz = get_settings().tz
    zone = ZoneInfo(tz)
    today = now.astimezone(zone).date()
    start, end = day_bounds(today, tz)
    day, is_today = today, True
    if not await _has_any(session, start, end):
        latest = await _latest_before(session, start)
        if latest is not None:
            day, is_today = latest.astimezone(zone).date(), False
            start, end = day_bounds(day, tz)
    real = set(await session.scalars(real_money_portfolio_ids()))
    drows = (await session.execute(
        select(Decision, Agent.name, Portfolio.name)
        .join(Agent, Agent.id == Decision.agent_id)
        .outerjoin(Portfolio, Portfolio.id == Decision.portfolio_id)
        .where(Decision.created_at >= start, Decision.created_at < end, _decision_scope())
        .order_by(Decision.created_at.desc(), Decision.id.desc())
        .limit(DECISIONS_MAX))).all()
    ids = [d.id for d, _, _ in drows]
    linked: dict[int, list[dict]] = {}
    if ids:
        for o, pname in (await session.execute(
                select(Order, Portfolio.name).join(Portfolio, Portfolio.id == Order.portfolio_id)
                .where(Order.decision_id.in_(ids),
                       Order.portfolio_id.in_(shown_portfolio_ids()))
                .order_by(Order.created_at, Order.id))).all():
            linked.setdefault(o.decision_id, []).append(_order_dto(o, pname, real))
    decisions = []
    for d, agent, pname in drows:
        orders = linked.get(d.id, [])
        action = (orders[0]["side_label"] if orders
                  else KIND_IT.get(d.kind, d.kind))
        decisions.append({
            "id": d.id, "at": d.created_at, "agent": agent, "portfolio": pname,
            "real": d.portfolio_id in real, "kind": d.kind, "kind_label": KIND_IT.get(d.kind, d.kind), "action": action,
            "symbols": list(d.symbols or [])[:6], "confidence": d.confidence,
            "expected": _expected(d.expected), "reason": _short(d.reason or d.summary),
            "outcome": d.outcome, "orders": orders})
    orows = (await session.execute(
        select(Order, Portfolio.name).join(Portfolio, Portfolio.id == Order.portfolio_id)
        .where(Order.created_at >= start, Order.created_at < end,
               Order.portfolio_id.in_(shown_portfolio_ids()))
        .order_by(Order.created_at.desc(), Order.id.desc()).limit(ORDERS_MAX))).all()
    frows = (await session.execute(
        select(Fill.symbol, Fill.side, Fill.qty, Fill.price, Fill.created_at, Fill.order_id,
               Portfolio.name, Fill.portfolio_id)
        .join(Portfolio, Portfolio.id == Fill.portfolio_id)
        .where(Fill.created_at >= start, Fill.created_at < end,
               Fill.portfolio_id.in_(shown_portfolio_ids()))
        .order_by(Fill.created_at.desc()).limit(DAY_FILLS_MAX))).all()
    notes = []
    if not is_today:
        notes.append(f"Oggi ancora nulla: ultimi del {day:%d/%m}.")
    elif not drows and not orows:
        notes.append("Nessuna decisione e nessun ordine finora.")
    return {"screen": "orders", "now": now, "day": day, "today": is_today,
            "decisions": decisions, "orders": [_order_dto(o, p, real) for o, p in orows],
            "fills": [{"portfolio": r.name, "real": r.portfolio_id in real, "symbol": r.symbol, "side": str(r.side),
                       "side_label": SIDE_IT.get(str(r.side), str(r.side)), "qty": r.qty,
                       "price": r.price, "at": r.created_at, "order_id": str(r.order_id)}
                      for r in frows],
            "notes": notes}


async def orders_screen(session: AsyncSession, *, now: datetime) -> dict[str, Any]:
    return await _orders_cache.get("orders", lambda: _orders_body(session, now))


# -- Andamento della campagna ------------------------------------------------------------

CHART_TTL_S = 60
_chart_cache = TtlCache(CHART_TTL_S)


async def _daily_values(session: AsyncSession, ids: list, first: date, last: date,
                        tz: str) -> dict[Any, dict[date, Decimal]]:
    """portfolio -> local day -> the last equity snapshot of that day (any kind)."""
    start, _ = day_bounds(first, tz)
    _, end = day_bounds(last, tz)
    day = func.date(func.timezone(tz, EquitySnapshot.ts)).label("day")
    rows = (await session.execute(
        select(EquitySnapshot.portfolio_id, day, EquitySnapshot.equity_eur)
        .ext(distinct_on(EquitySnapshot.portfolio_id, day))
        .where(EquitySnapshot.portfolio_id.in_(ids), EquitySnapshot.ts >= start,
               EquitySnapshot.ts < end)
        .order_by(EquitySnapshot.portfolio_id, day, EquitySnapshot.ts.desc(),
                  EquitySnapshot.id.desc()))).all()
    out: dict[Any, dict[date, Decimal]] = {}
    for pid, d, eq in rows:
        out.setdefault(pid, {})[d] = eq
    return out


async def _chart_twins(session: AsyncSession, ports, start: date, days: list[date],
                       now: datetime, tz: str) -> dict[Any, dict[str, Any]]:
    """original -> {id, name, values (day by day, None before its first value), start_eur,
    value_eur, change_pct, since, original_start_eur, original_change_pct, note} of its
    twin («Gemelli senza agenti», `twins.compare`): both changes from the twin's start,
    `original_start_eur` the original's value then (the chart draws the twin from it)."""
    originals = [await session.get(Portfolio, p.id) for p in ports]
    rows = await comparison(session, [o for o in originals if o is not None], start, now)
    twin_ids = [r["twin"]["id"] for r in rows if r["twin"]]
    if not twin_ids or not days:
        return {}
    values = await _daily_values(session, twin_ids, days[0], days[-1], tz)
    out = {}
    for r in rows:
        t = r["twin"]
        if t is None:
            continue
        own, carried, line = values.get(uuid.UUID(t["id"]), {}), None, []
        for d in days:
            carried = own.get(d, carried)
            line.append(carried.quantize(_PCT) if carried is not None else None)
        out[uuid.UUID(r["id"])] = {
            "id": t["id"], "name": t["name"], "values": line, "start_eur": t["start_eur"],
            "value_eur": t["value_eur"], "change_pct": t["change_pct"], "since": t["since"],
            "original_start_eur": r["start_eur"], "original_change_pct": r["change_pct"],
            "note": r["note"]}
    return out


async def _chart_flows(session: AsyncSession, qs: Any, ids: list, seeds: dict,
                       series: dict[Any, list[Decimal | None]], start_at: datetime,
                       day_ends: list[datetime], now: datetime) -> dict[Any, Any]:
    """portfolio -> its deposits and withdrawals after its first point on the chart
    (`start_at` with a value before the start, else the end of its first day), [{ts, eur}]
    in EUR as `equity-history` carries them (`performance.history.portfolio_flows`; None:
    a currency without a rate): the TV takes them out of the change of the real accounts,
    as the dashboard's «Conti reali». Empty without the quotes."""
    if qs is None:
        return {}
    firsts: dict[Any, list] = {}
    for pid in ids:
        if pid in seeds:
            firsts[pid] = [(start_at, seeds[pid])]
        else:
            k = next((k for k, v in enumerate(series[pid]) if v is not None), None)
            if k is not None:
                firsts[pid] = [(day_ends[k], series[pid][k])]
    return await portfolio_flows(session, qs, firsts, now)


async def _chart_body(session: AsyncSession, now: datetime, qs: Any = None) -> dict[str, Any]:
    tz = get_settings().tz
    zone = ZoneInfo(tz)
    data = load_roadmap()
    live = await live_numbers(session, data, now, zone, qs)
    c = data["campaign"]
    start, end = date.fromisoformat(c["start"]), date.fromisoformat(c["end"])
    today = now.astimezone(zone).date()
    last = min(today, end)
    days = [start + timedelta(days=k) for k in range((last - start).days + 1)]
    ports = (await session.execute(
        select(Portfolio.id, Portfolio.name, Portfolio.code)
        .where(Portfolio.id.in_(shown_portfolio_ids())).order_by(Portfolio.name))).all()
    ids = [p.id for p in ports]
    real = set(await session.scalars(real_money_portfolio_ids())) if ids else set()
    values = await _daily_values(session, ids, start, last, tz) if ids and days else {}
    seeds: dict[Any, Decimal] = {}
    if ids and days:
        before, _ = day_bounds(start, tz)
        seeds = dict((await session.execute(
            select(EquitySnapshot.portfolio_id, EquitySnapshot.equity_eur)
            .ext(distinct_on(EquitySnapshot.portfolio_id))
            .where(EquitySnapshot.portfolio_id.in_(ids), EquitySnapshot.ts < before)
            .order_by(EquitySnapshot.portfolio_id, EquitySnapshot.ts.desc(),
                      EquitySnapshot.id.desc()))).all())
    series: dict[Any, list[Decimal | None]] = {}
    for pid in ids:
        carried, own = seeds.get(pid), values.get(pid, {})
        line: list[Decimal | None] = []
        for d in days:
            carried = own.get(d, carried)
            line.append(carried.quantize(_PCT) if carried is not None else None)
        series[pid] = line
    # owner 09/12: only real accounts listed: the total is theirs (nothing simulated to
    # mix with); otherwise the real ones are never summed
    only_real = bool(ids) and all(pid in real for pid in ids)
    total: list[Decimal | None] = []
    for k in range(len(days)):
        vals = [series[pid][k] for pid in ids
                if (only_real or pid not in real) and series[pid][k] is not None]
        total.append(sum(vals, Decimal(0)).quantize(_PCT) if vals else None)
    twins = await _chart_twins(session, ports, start, days, now, tz) if ids else {}
    goal = live["goal"]
    chart_goal = None
    if goal:
        pace = _pace(goal, c["goal"].get("kind", "min"), now, zone)
        period = Period(goal["period_start"], goal["period_end"])
        chart_goal = {
            **{k: goal[k] for k in ("label", "name", "start_eur", "target_eur",
                                    "current_eur", "flows_eur", "change_eur", "pct",
                                    "target_pct")},
            "period_start": local_midnight(period.start, zone),
            "period_end": local_midnight(period.end + timedelta(days=1), zone),
            "elapsed_pct": elapsed_pct(period, now.astimezone(zone)),
            "pace": pace, "expected_eur": _expected_today(pace),
        }
    start_at = local_midnight(start, zone)
    day_ends = [min(now, local_midnight(d + timedelta(days=1), zone)) for d in days]
    flows = await _chart_flows(session, qs, ids, seeds, series, start_at, day_ends, now)
    notes = list(live["notes"])
    if days and all(v is None for v in total):
        notes.append("Nessun valore registrato nei giorni della campagna.")
    return {
        "screen": "campaign_chart", "now": now,
        "campaign": {"name": await _campaign_name(session, c), **live["campaign"]},
        "days": days, "total": total, "total_real": only_real,
        "start_at": start_at,
        "end_at": local_midnight(end + timedelta(days=1), zone),
        "day_ends": day_ends,
        "portfolios": [{"id": str(p.id), "name": p.name, "code": p.code,
                        "real": p.id in real, "start_eur": seeds[p.id].quantize(_PCT) if p.id in seeds else None,
                        "values": series[p.id], "twin": twins.get(p.id),
                        "flows": flows.get(p.id, [])} for p in ports],
        "goal": chart_goal,
        "equity": live["equity"], "notes": notes,
    }


async def campaign_chart_screen(session: AsyncSession, *, now: datetime,
                                qs: Any = None) -> dict[str, Any]:
    return await _chart_cache.get("chart", lambda: _chart_body(session, now, qs))
