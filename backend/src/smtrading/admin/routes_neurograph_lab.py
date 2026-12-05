"""Admin API of the «Sestante» page: the agents' Sestante tools tried by hand, admin only, never MCP.

    GET  /api/neurograph-lab/{symbol}?timeframe=1d|1h&horizon=1..20
            {symbol, name, asset_class, timeframe, horizon, bars: [{ts, open, high, low, close, volume}],
             forecast: the answer of get_forecast | null, regime: the answer of get_regime | null,
             error: {code, message} | null}
            the bars are the same the tool sends (the last 600 closed bars); a Sestante failure keeps the bars
            and answers the error beside them
    POST /api/neurograph-lab/{symbol}/bracket  {side: buy|sell, stop, target, entry?, timeframe?, horizon?}
            the answer of get_bracket_odds (400 INVALID_ORDER for a bracket on the wrong side of the entry,
            PROVIDER_UNAVAILABLE when Sestante is not configured or does not answer)

    GET  /api/neurograph-lab/tools
            {tools: [{name, label_it, calls_24h, calls_7d, errors_24h, errors_7d, last_call, used_by_7d: [agent]}],
             agents: [the active agents], at}
            the MCP tools that call Sestante (the «Sestante» destination of the «Fiume dei flussi» map,
            `flow.map.TOOL_DEST`: no hand list) and the agents' use of each, from `mcp_audit_log` (an error: any
            outcome but ok). Every active agent can call them (no per-tool permission).

Only instruments already in the catalog (404 otherwise): the page discovers nothing. The calls reach Sestante
exactly as the agents' calls do (SMTrading calls Sestante, never the reverse); the answers are risk measures and
the page places no order.
"""

from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from smtrading.admin.auth import DbSession, require_admin
from smtrading.admin.routes_explore import _bar_dto, _instrument
from smtrading.agents.models import Agent, McpAuditLog
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.flow.map import TOOL_DEST
from smtrading.marketdata.indicators_service import fetch_bars
from smtrading.marketdata.types import Timeframe
from smtrading.mcp.tools_bracket import _price, bracket_from_bars
from smtrading.mcp.tools_forecast import MAX_HORIZON, N_BARS, forecast_from_bars
from smtrading.mcp.tools_regime import regime_from_bars

router = APIRouter(prefix="/api/neurograph-lab", tags=["neurograph"], dependencies=[Depends(require_admin)])

NG_DEST = "ng"
# what each Sestante tool gives, in plain Italian (a test keeps it complete)
TOOL_LABEL_IT = {
    "get_forecast": "La forchetta di rischio: dove starà il prezzo 8 volte su 10 fra qualche barra",
    "get_bracket_odds": "Per uno stop e un obiettivo: quante volte si tocca prima l'uno o l'altro, al netto dei costi",
    "get_regime": "Il rischio di adesso: volatilità rispetto alla storia, movimento recente, eventi",
    "get_market_link": "Quanto si muove di solito un'azione quando il suo indice fa un certo movimento",
    "get_short_check": "Prima di uno short: i pericoli (volatilità molto alta, trimestrale vicina) con un semaforo",
    "get_trend_status": "Dove sta un titolo rispetto alla sua media a 200 giorni",
    "get_portfolio_risk": "Quanto può perdere in un giorno tutto il portafoglio (1 giorno su 20) e quali posizioni portano il rischio",
}


def neurograph_tool_names() -> list[str]:
    """The MCP tools that call Sestante, from the «Fiume dei flussi» map."""
    return sorted(name for name, dest in TOOL_DEST.items() if dest == NG_DEST)


@router.get("/tools")
async def tools(session: DbSession) -> dict:
    names = neurograph_tool_names()
    now = datetime.now(UTC)
    day, week = now - timedelta(days=1), now - timedelta(days=7)
    agent_call = (McpAuditLog.method.in_(names), McpAuditLog.agent_id.is_not(None))
    failed = McpAuditLog.outcome != "ok"
    recent = McpAuditLog.created_at > day
    counts = {r.method: r for r in (await session.execute(
        select(McpAuditLog.method,
               func.count().filter(recent).label("calls_24h"),
               func.count().label("calls_7d"),
               func.count().filter(recent, failed).label("errors_24h"),
               func.count().filter(failed).label("errors_7d"))
        .where(*agent_call, McpAuditLog.created_at > week)
        .group_by(McpAuditLog.method))).all()}
    used: dict[str, list[str]] = {}
    for r in (await session.execute(
            select(McpAuditLog.method, Agent.name).distinct()
            .join(Agent, Agent.id == McpAuditLog.agent_id)
            .where(*agent_call, McpAuditLog.created_at > week)
            .order_by(McpAuditLog.method, Agent.name))).all():
        used.setdefault(r.method, []).append(r.name)
    out = []
    for name in names:
        last = await session.scalar(  # one tool's latest call: the (method, created_at) index
            select(func.max(McpAuditLog.created_at)).where(McpAuditLog.method == name,
                                                           McpAuditLog.agent_id.is_not(None)))
        c = counts.get(name)
        out.append({"name": name, "label_it": TOOL_LABEL_IT.get(name, ""),
                    "calls_24h": c.calls_24h if c else 0, "calls_7d": c.calls_7d if c else 0,
                    "errors_24h": c.errors_24h if c else 0, "errors_7d": c.errors_7d if c else 0,
                    "last_call": last.isoformat() if last else None, "used_by_7d": used.get(name, [])})
    agents = list(await session.scalars(select(Agent.name).where(Agent.active.is_(True)).order_by(Agent.name)))
    return {"tools": out, "agents": agents, "at": now.isoformat()}


def _router(request: Request):
    r = request.app.state.mcp_runtime.router
    if r is None:
        raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE, "dati di mercato non disponibili")
    return r


@router.get("/{symbol}")
async def lab(request: Request, symbol: str, session: DbSession,
              timeframe: Literal["1d", "1h"] = "1d",
              horizon: int = Query(5, ge=1, le=MAX_HORIZON)) -> dict:
    instr = await _instrument(session, symbol)
    tf = Timeframe(timeframe)
    bars = await fetch_bars(_router(request), instr.symbol, tf, N_BARS)
    forecast: dict[str, Any] | None = None
    error = None
    try:
        forecast = await forecast_from_bars(session, instr.symbol, tf, horizon, bars)
    except SMTError as exc:
        error = {"code": str(exc.code), "message": exc.message}
    regime: dict[str, Any] | None = None
    if error is None:  # Sestante answers: the risk context too (get_regime)
        try:
            regime = await regime_from_bars(session, instr.symbol, tf, horizon, bars)
        except SMTError:
            regime = None
    return {"symbol": instr.symbol, "name": instr.name, "asset_class": instr.asset_class.value,
            "timeframe": tf.value, "horizon": horizon, "bars": [_bar_dto(b) for b in bars],
            "forecast": forecast, "regime": regime, "error": error}


class BracketIn(BaseModel):
    side: Literal["buy", "sell"]
    stop: float = Field(gt=0)
    target: float = Field(gt=0)
    entry: float | None = Field(None, gt=0)
    timeframe: Literal["1d", "1h"] = "1d"
    horizon: int = Field(10, ge=1, le=MAX_HORIZON)


@router.post("/{symbol}/bracket")
async def bracket(request: Request, symbol: str, body: BracketIn, session: DbSession) -> dict:
    instr = await _instrument(session, symbol)
    tf = Timeframe(body.timeframe)
    bars = await fetch_bars(_router(request), instr.symbol, tf, N_BARS)
    entry = _price(body.entry, "entry") if body.entry is not None else None
    return await bracket_from_bars(session, instr.symbol, tf, body.horizon, body.side == "buy",
                                   body.stop, body.target, entry, bars)
