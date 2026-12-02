"""get_decision_costs: what deciding costs (the agents' LLM / API cost) next to what the portfolios made, read only.

From SMTrading's own database, the same sources as the nightly «portafoglio» file for Neurograph
(`smtrading.neurograph.portafoglio`):
- the cost: `agent_cost_days` (the «costo» rows), per local day and Paperclip agent, in USD, as read by the Paperclip
  reader. Every agent of the company counts, whatever portfolio is asked: the cost is the team's;
- the result: the equity snapshots (the «valore» rows), the last one of each local day, net of the deposits and
  withdrawals between two snapshots (`risk.daily_loss.net_cash_flows_eur`), in EUR. Only the portfolios the calling
  agent can read (all its portfolios, or the one asked).

The window is the last `days` local days, today included (today's cost and value are still moving). The yearly cost at the
current pace is the window's cost over the days from the first day with a cost row, times 365. Neutral numbers, no
advice; nothing here places or changes an order.
"""

from datetime import date, datetime, timedelta
from decimal import Decimal, localcontext
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult
from sqlalchemy import Date, cast, func, select
from sqlalchemy.dialects.postgresql import distinct_on

from smtrading.agents.models import AgentPortfolio
from smtrading.agents.service import require_permission
from smtrading.common.config import get_settings
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.mcp.dto import parse_int
from smtrading.mcp.runtime import ToolCtx, run_tool
from smtrading.paperclip.models import AgentCostDay
from smtrading.portfolios.models import Portfolio, PortfolioStatus
from smtrading.risk.daily_loss import net_cash_flows_eur
from smtrading.risk.models import EquitySnapshot

MAX_DAYS = 365
_PREC = 60
_CENT = Decimal("0.01")
_RATE = Decimal("0.000001")
NOTE = ("Neutral numbers, no advice. cost: what the agents' runs cost (LLM / API, from Paperclip), the whole team, in "
        "USD; result: the change of the portfolios' value net of deposits and withdrawals, in EUR. Today is partial. "
        "cost_usd_per_eur_result is null when the result is not positive.")


def _money(v: Decimal) -> Decimal:
    return v.quantize(_CENT)


def _days(v: Any) -> int:
    n = parse_int(v, "days", 1, MAX_DAYS)
    return 30 if n is None else n


async def _portfolios(ctx: ToolCtx, portfolio: Any) -> list[Portfolio]:
    """The portfolios the agent can read (not archived); `portfolio` narrows to one, by id or code."""
    rows = list(await ctx.session.scalars(
        select(Portfolio).join(AgentPortfolio, AgentPortfolio.portfolio_id == Portfolio.id)
        .where(AgentPortfolio.agent_id == ctx.agent_id, Portfolio.status != PortfolioStatus.archived)
        .order_by(Portfolio.name)))
    if portfolio is None or (isinstance(portfolio, str) and not portfolio.strip()):
        return rows
    if not isinstance(portfolio, str):
        raise SMTError(ErrorCode.INVALID_ORDER, "portfolio must be a portfolio id or code", {"field": "portfolio"})
    want = portfolio.strip()
    try:
        pid = UUID(want)
    except ValueError:
        pid = None
    if pid is not None:
        await require_permission(ctx.session, ctx.agent_id, pid, "read")
        return [p for p in rows if p.id == pid]
    found = [p for p in rows if p.code and p.code.casefold() == want.casefold()]
    if not found:
        raise SMTError(ErrorCode.NOT_FOUND, "portfolio not found", {"portfolio": want})
    return found


async def _costs(ctx: ToolCtx, first: date, last: date) -> dict:
    rows = (await ctx.session.execute(
        select(AgentCostDay).where(AgentCostDay.day >= first, AgentCostDay.day <= last)
        .order_by(AgentCostDay.day, AgentCostDay.paperclip_agent_id))).scalars().all()
    by_day: dict[date, dict] = {}
    by_agent: dict[str, dict] = {}
    api = sub = other = Decimal(0)
    runs = 0
    for c in rows:
        a, s, o = Decimal(c.api_usd or 0), Decimal(c.subscription_usd or 0), Decimal(c.other_usd or 0)
        api, sub, other, runs = api + a, sub + s, other + o, runs + int(c.runs or 0)
        d = by_day.setdefault(c.day, {"day": c.day, "usd": Decimal(0), "runs": 0})
        d["usd"] += a + s + o
        d["runs"] += int(c.runs or 0)
        g = by_agent.setdefault(c.paperclip_agent_id, {"agent": c.paperclip_agent_name or c.paperclip_agent_id,
                                                       "usd": Decimal(0), "api_usd": Decimal(0), "runs": 0})
        g["usd"] += a + s + o
        g["api_usd"] += a
        g["runs"] += int(c.runs or 0)
    agents = sorted(by_agent.values(), key=lambda g: (-g["usd"], g["agent"]))
    return {"total_usd": _money(api + sub + other), "api_usd": _money(api), "subscription_usd": _money(sub),
            "other_usd": _money(other), "runs": runs,
            "first_day": min(by_day) if by_day else None,
            "by_day": [{**d, "usd": _money(d["usd"])} for _, d in sorted(by_day.items())],
            "by_agent": [{**g, "usd": _money(g["usd"]), "api_usd": _money(g["api_usd"])} for g in agents]}


async def _portfolio_result(ctx: ToolCtx, p: Portfolio, first: date, last: date, zone: ZoneInfo) -> dict:
    local_day = cast(func.timezone(zone.key, EquitySnapshot.ts), Date)
    start = datetime.combine(first, datetime.min.time(), zone)
    base = (await ctx.session.execute(
        select(EquitySnapshot.ts, EquitySnapshot.equity_eur)
        .where(EquitySnapshot.portfolio_id == p.id, EquitySnapshot.ts < start)
        .order_by(EquitySnapshot.ts.desc(), EquitySnapshot.id.desc()).limit(1))).first()
    ends = (await ctx.session.execute(
        select(local_day, EquitySnapshot.ts, EquitySnapshot.equity_eur).ext(distinct_on(local_day))
        .where(EquitySnapshot.portfolio_id == p.id, EquitySnapshot.ts >= start, local_day <= last)
        .order_by(local_day, EquitySnapshot.ts.desc(), EquitySnapshot.id.desc()))).all()
    item: dict[str, Any] = {"portfolio_id": p.id, "name": p.name, "code": p.code, "start_eur": None, "end_eur": None,
                            "flows_eur": None, "change_eur": None, "by_day": []}
    prev = (base[0], Decimal(base[1])) if base is not None else None
    flows_total = change_total = Decimal(0)
    for day, ts, equity in ends:
        equity = Decimal(equity)
        if prev is None:  # no snapshot before the window: the first one is the start
            prev = (ts, equity)
            item["start_eur"] = _money(equity)
            item["by_day"].append({"day": day, "end_eur": _money(equity), "change_eur": None})
            continue
        if item["start_eur"] is None:
            item["start_eur"] = _money(prev[1])
        flows = await net_cash_flows_eur(ctx.session, ctx.qs, p.id, prev[0], ts)
        with localcontext() as c:
            c.prec = _PREC
            change = equity - prev[1] - flows
        flows_total += flows
        change_total += change
        item["by_day"].append({"day": day, "end_eur": _money(equity), "change_eur": _money(change)})
        prev = (ts, equity)
    if ends:
        item.update(end_eur=_money(Decimal(ends[-1][2])), flows_eur=_money(flows_total), change_eur=_money(change_total))
    return item


def totals(cost_usd: Decimal, result_eur: Decimal | None, usd_eur: Decimal | None, pace_days: int) -> dict:
    """The window's totals: the cost in EUR (when the rate is known), the result after the cost, the cost per euro of
    result (only for a positive result) and the yearly cost at the window's pace."""
    with localcontext() as c:
        c.prec = _PREC
        cost_eur = cost_usd * usd_eur if usd_eur is not None else None
        return {
            "cost_usd": _money(cost_usd),
            "usd_eur_rate": usd_eur.quantize(_RATE) if usd_eur is not None else None,
            "cost_eur": _money(cost_eur) if cost_eur is not None else None,
            "result_eur": _money(result_eur) if result_eur is not None else None,
            "result_after_cost_eur": (_money(result_eur - cost_eur)
                                      if result_eur is not None and cost_eur is not None else None),
            "cost_usd_per_eur_result": ((cost_usd / result_eur).quantize(_CENT)
                                        if result_eur is not None and result_eur > 0 else None),
            "pace_days": pace_days,
            "yearly_cost_usd_at_pace": _money(cost_usd / pace_days * 365) if pace_days > 0 else None,
        }


async def _get_decision_costs(ctx: ToolCtx, days: Any, portfolio: Any) -> dict:
    n = _days(days)
    zone = ZoneInfo(get_settings().tz)
    last = datetime.now(zone).date()
    first = last - timedelta(days=n - 1)
    portfolios = await _portfolios(ctx, portfolio)
    costs = await _costs(ctx, first, last)
    results = [await _portfolio_result(ctx, p, first, last, zone) for p in portfolios]
    with_data = [r["change_eur"] for r in results if r["change_eur"] is not None]
    result = sum(with_data, Decimal(0)) if with_data else None
    try:
        usd_eur = Decimal(await ctx.qs.get_fx_rate("USD", "EUR"))
    except Exception:  # noqa: BLE001 - no rate: the totals stay in USD
        usd_eur = None
    first_cost = costs.pop("first_day")
    pace = (last - first_cost).days + 1 if first_cost is not None else 0
    return {"from": first, "to": last, "days": n, "costs": costs, "portfolios": results,
            "totals": totals(costs["total_usd"], result, usd_eur, pace), "note": NOTE}


def register(mcp: MCPServer) -> None:
    @mcp.tool(structured_output=False)
    async def get_decision_costs(days: int | str | None = 30, portfolio: str | None = None) -> CallToolResult:
        """What deciding costs next to what the portfolios made, over the last `days` days (1-365, default 30, today
        included and partial). Read only, from SMTrading's database. Result: {from, to, days, costs: {total_usd,
        api_usd, subscription_usd, other_usd, runs, by_day: [{day, usd, runs}], by_agent: [{agent, usd, api_usd,
        runs}]} (the LLM / API cost of every agent of the team, USD), portfolios: [{portfolio_id, name, code,
        start_eur, end_eur, flows_eur, change_eur, by_day: [{day, end_eur, change_eur}]}] (value change net of
        deposits and withdrawals, EUR; the portfolios you can read, or only `portfolio`, an id or code), totals:
        {cost_usd, usd_eur_rate, cost_eur, result_eur, result_after_cost_eur, cost_usd_per_eur_result (null when the
        result is not positive), pace_days, yearly_cost_usd_at_pace}, note}. Neutral numbers, no advice."""
        return await run_tool("get_decision_costs", {"days": days, "portfolio": portfolio},
                              lambda ctx: _get_decision_costs(ctx, days, portfolio))
