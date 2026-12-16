"""get_snapshot, the «fotografia del giro» (E20, owner 15/12/2026): in one read-only call what the
agents read at every cycle with the single tools (5 days to 15/12: get_decisions 153, get_positions
149, list_portfolios 126, get_risk_limits 125, get_activity_feed 124, get_triggered_alerts 92,
list_orders 60, get_trading_halt 58, get_market_status 51).

Nothing new: each section is the single tool's own function, called as the calling agent (same
portfolios, same permissions, same answer), and only when the agent's role has that tool. The
sections run side by side (at most PARALLEL at once), each in its own session, all within SECTION_CAP_S (below run_tool's
CAP_S, the about 10 s Paperclip limit on a tool call): a section that fails or is slow is null
and listed in `non_disponibili` (with the single tool to call instead), the others answer.
get_regime is not a section (a per-symbol Sestante call): the agents call it as before.

`giro`: the reasons the agent's last controlled run started (E19, `giri`), when it started in the
last GIRO_MAX_AGE; else null."""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult
from sqlalchemy import select

from smtrading.agents.service import agent_portfolio_ids, require_permission
from smtrading.mcp import (
    tools_activity,
    tools_alerts,
    tools_halt,
    tools_market,
    tools_orders,
    tools_portfolio,
)
from smtrading.mcp.dto import parse_int, parse_uuid, to_jsonable
from smtrading.mcp.roles import agent_role, allowed
from smtrading.mcp.runtime import ToolCtx, get_runtime, run_tool

log = logging.getLogger(__name__)

SECTION_CAP_S = 6.5
# sections at the same time: each holds a database connection (the api's pool is 5 + 10 for every
# request, the order tools' included)
PARALLEL = 3
GIRO_MAX_AGE = timedelta(hours=3)
FEED_LIMIT, ALERTS_LIMIT, DECISIONS_LIMIT, RULES_LIMIT = 30, 20, 20, 200


async def _market_status_section(ctx: ToolCtx) -> Any:
    return tools_market._market_status(None)


async def _giro(ctx: ToolCtx) -> dict | None:
    from smtrading.giri.models import STARTED, Giro

    g = await ctx.session.scalar(
        select(Giro).where(Giro.agent_id == ctx.agent_id, Giro.esito.in_(STARTED),
                           Giro.fire_at >= datetime.now(UTC) - GIRO_MAX_AGE)
        .order_by(Giro.fire_at.desc()).limit(1))
    if g is None:
        return None
    return {"routine": g.routine, "orario": g.fire_at, "perche": g.perche,
            "motivi": [m.get("testo") for m in g.motivi or [] if isinstance(m, dict)]}


async def _snapshot(ctx: ToolCtx, portfolio_id: Any, feed_after_id: Any, alerts_after_id: Any) -> dict:
    pid = parse_uuid(portfolio_id, "portfolio_id")
    if pid is not None:
        await require_permission(ctx.session, ctx.agent_id, pid, "read")
        pids = [pid]
    else:
        pids = await agent_portfolio_ids(ctx.session, ctx.agent_id)
    feed_cursor = parse_int(feed_after_id, "feed_after_id", 0)
    alerts_cursor = parse_int(alerts_after_id, "alerts_after_id", 0)
    role = await agent_role(ctx.agent_id)

    async def per_portfolio(fn) -> dict[str, Any]:
        return {str(p): await fn(p) for p in pids}

    # name -> (the single tool it stands for, its body on a ToolCtx)
    sections: dict[str, tuple[str, Any]] = {
        "portafogli": ("list_portfolios", lambda c: tools_portfolio._list_portfolios(c)),
        "posizioni": ("get_positions", lambda c: per_portfolio(
            lambda p: tools_portfolio._positions(c, str(p)))),
        "limiti": ("get_risk_limits", lambda c: per_portfolio(
            lambda p: tools_portfolio._risk_limits(c, str(p)))),
        "blocchi": ("get_trading_halt", lambda c: tools_halt._get_trading_halt(
            c, str(pid) if pid else None)),
        "ordini_aperti": ("list_orders", lambda c: tools_orders._list_orders(
            c, str(pid) if pid else None, "open", 100)),
        "allarmi": ("get_triggered_alerts", lambda c: tools_alerts._get_triggered_alerts(
            c, None, alerts_cursor, ALERTS_LIMIT)),
        "attivita": ("get_activity_feed", lambda c: tools_activity._get_activity_feed(
            c, feed_cursor, None, FEED_LIMIT)),
        "decisioni": ("get_decisions", lambda c: tools_activity._get_decisions(
            c, str(pid) if pid else None, None, None, None, DECISIONS_LIMIT)),
        "regole_del_team": ("get_decisions", lambda c: tools_activity._get_decisions(
            c, None, None, "team_rule", None, RULES_LIMIT)),
        "mercati": ("get_market_status", lambda c: _market_status_section(c)),
    }
    wanted = {name: spec for name, spec in sections.items() if allowed(role, spec[0])}
    runtime = get_runtime()
    gate = asyncio.Semaphore(PARALLEL)

    async def run(name: str, body) -> Any:
        async with gate, runtime.sessionmaker() as session:
            c = ToolCtx(session, ctx.agent_id, ctx.qs, ctx.redis, ctx.router)
            try:
                return to_jsonable(await body(c))  # rendered while its session is open
            finally:
                await session.rollback()  # read only

    tasks = {name: asyncio.create_task(run(name, body)) for name, (_, body) in wanted.items()}
    giro_task = asyncio.create_task(run("giro", _giro))
    done, pending = await asyncio.wait({*tasks.values(), giro_task}, timeout=SECTION_CAP_S)
    for t in pending:
        t.cancel()
    out: dict[str, Any] = {"as_of": datetime.now(UTC)}
    missing = []
    for name, task in tasks.items():
        tool = wanted[name][0]
        if task in done and task.exception() is None:
            out[name] = task.result()
            continue
        out[name] = None
        if task in done:
            exc = task.exception()
            log.warning("get_snapshot: section %s failed: %s", name, type(exc).__name__)
            why = getattr(exc, "message", None) or "errore"
        else:
            why = "lenta"
        missing.append({"sezione": name, "motivo": why, "usa": tool})
    out["giro"] = giro_task.result() if giro_task in done and giro_task.exception() is None else None
    out["non_disponibili"] = missing
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)
    return out


def register(mcp: MCPServer) -> None:
    @mcp.tool(structured_output=False)
    async def get_snapshot(portfolio_id: str | None = None, feed_after_id: int | str | None = None,
                           alerts_after_id: int | str | None = None) -> CallToolResult:
        """The «fotografia del giro»: in ONE read-only call what each cycle reads with the single
        tools, for your portfolios (portfolio_id, id or code: only that one). Same data and
        permissions as the single tools: {as_of, portafogli (list_portfolios), posizioni
        ({portfolio_id: get_positions}), limiti ({portfolio_id: get_risk_limits}), blocchi
        (get_trading_halt), ordini_aperti (list_orders status "open"), allarmi
        (get_triggered_alerts, limit 20; alerts_after_id = your cursor), attivita
        (get_activity_feed, limit 30; feed_after_id = your cursor), decisioni (get_decisions, the
        latest 20), regole_del_team (get_decisions kind team_rule), mercati (get_market_status),
        giro (why this run started: {routine, orario, perche, motivi}, or null), non_disponibili
        ([{sezione, motivo, usa}]: a section null because it failed or was slow: call the tool in
        `usa`)}. Only the sections whose tool your role has. Use it as the first step of a cycle;
        the single tools stay for details (get_regime, get_quote, ...)."""
        params = {"portfolio_id": portfolio_id, "feed_after_id": feed_after_id,
                  "alerts_after_id": alerts_after_id}
        return await run_tool("get_snapshot", params,
                              lambda ctx: _snapshot(ctx, portfolio_id, feed_after_id, alerts_after_id))
