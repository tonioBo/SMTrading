"""Lab tools (spec 2026-12-05-strategie-sperimentali): run_lab_backtest, run_lab_holdout,
get_lab_status, get_lab_code.

The Sperimentatore writes a strategy as Python code (`def signals(data)`) plus a declaration
(universe, data sets, warm-up, description, optional stop). run_lab_backtest registers the
code (same SHA-256 = same strategy, `lab.runner.create_lab_strategy`) and queues a
development run on the visible period (the last 12 months are held out); the result is read
with get_backtest like every backtest of the agent. run_lab_holdout queues the one final run
on the held-out months, once per code. get_lab_status joins the strategies with their
lifecycle (`lab.lifecycle`, the CEO's decisions) and the promotion criteria (`lab.criteria`).
Who calls which: `mcp.roles` (run_* only the Sperimentatore).
"""

import re
from datetime import date, datetime
from types import SimpleNamespace
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult
from sqlalchemy import func, select

from smtrading.backtest.models import Backtest
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.lab.criteria import Criteria, lab_criteria
from smtrading.lab.declaration import parse_declaration
from smtrading.lab.lifecycle import EXPERIMENTAL, MAX_EXPERIMENTAL, LabState, lab_lifecycle
from smtrading.lab.models import LabNight, LabSignal, LabStrategy
from smtrading.lab.runner import (
    ROME,
    attempts_this_month,
    create_lab_strategy,
    enqueue_lab_backtest,
    get_lab_strategy,
    lab_period,
)
from smtrading.mcp.dto import parse_ts
from smtrading.mcp.runtime import ToolCtx, run_tool

Num = str | int | float | None
CODE_MAX_BYTES = 100 * 1024
IN_PROVA = "in_prova"  # no decision of the CEO yet
_SIGNALS_DEF = re.compile(r"^def signals\s*\(", re.MULTILINE)


def _invalid(field: str, message: str) -> SMTError:
    return SMTError(ErrorCode.INVALID_ORDER, message, {"field": field})


def audit_params(arguments: dict[str, Any]) -> dict[str, Any]:
    """What the audit keeps of a run_lab_backtest call: everything but the code (kept, once,
    in lab_strategies), of which only the size in bytes."""
    code = arguments.get("code")
    return {**{k: v for k, v in arguments.items() if k != "code"},
            "code_bytes": len(code.encode("utf-8")) if isinstance(code, str) else None}


def check_code(code: Any) -> None:
    if not isinstance(code, str) or not code.strip():
        raise _invalid("code", "code: il testo Python della strategia")
    if len(code.encode("utf-8")) > CODE_MAX_BYTES:
        raise _invalid("code", f"code: al massimo {CODE_MAX_BYTES // 1024} KB")
    if not _SIGNALS_DEF.search(code):
        raise _invalid("code", "code: manca la funzione «def signals(data)» al primo livello")


def _day(v: Any, field: str) -> date:
    ts = parse_ts(v, field)
    if ts is None:
        raise _invalid(field, "indica from_date e to_date (AAAA-MM-GG)")
    return ts.date()


def slots_free(states: dict[str, LabState]) -> int:
    live = sum(1 for s in states.values() if s.status == EXPERIMENTAL and not s.over_cap)
    return max(0, MAX_EXPERIMENTAL - live)


def backtest_summary(bt: Any) -> dict[str, Any] | None:
    """A lab run in short (the CEO cannot read the agent's backtests with get_backtest)."""
    if bt is None:
        return None
    result = bt.result if isinstance(bt.result, dict) else {}
    metrics = result.get("metrics")
    return {"backtest_id": bt.id, "kind": (bt.params or {}).get("kind"),
            "status": getattr(bt.status, "value", bt.status),
            "from_date": bt.start.date(), "to_date": bt.end.date(),
            "metrics": metrics if isinstance(metrics, dict) else None, "error": bt.error}


def strategy_view(row: Any, state: LabState | None, criteria: Criteria | None,
                  last_signals_day: date | None, nights_without_signals: int, *,
                  development: dict[str, Any] | None = None,
                  holdout: dict[str, Any] | None = None,
                  trial: dict[str, Any] | None = None) -> dict[str, Any]:
    decl = row.declaration or {}
    return {
        "ref": row.ref, "status": state.status if state else IN_PROVA,
        "active": bool(state and state.active), "over_cap": bool(state and state.over_cap),
        "since": state.since if state else None,
        "description": decl.get("description"), "universe": decl.get("universe") or [],
        "sets": decl.get("sets") or [], "macro_series": decl.get("macro_series") or [],
        "warmup_days": decl.get("warmup_days", 0), "stop_pct": decl.get("stop_pct"),
        "sha256": row.sha256, "created_at": row.created_at,
        "last_backtest_id": row.last_backtest_id, "holdout_backtest_id": row.holdout_backtest_id,
        "criteria": criteria, "last_signals_day": last_signals_day,
        "nights_without_signals": nights_without_signals,
        "development": development, "holdout": holdout, "trial": trial,
    }


def _bad_nights(nights: list[LabNight]) -> int:
    """Consecutive non-ok nights from the newest (``nights`` newest first)."""
    n = 0
    for x in nights:
        if x.status == "ok":
            break
        n += 1
    return n


async def _runs(s: Any, rows: list[LabStrategy]
                ) -> tuple[dict[str, dict | None], dict[str, dict | None]]:
    """Per ref the summary of the newest development run and of the hold-out run (the
    metrics only: the trades stay in the database)."""
    refs = [r.ref for r in rows]
    if not refs:
        return {}, {}
    cols = (Backtest.id, Backtest.status, Backtest.start, Backtest.end, Backtest.error,
            Backtest.params, Backtest.result["metrics"].label("metrics"))
    dev: dict[str, dict | None] = {}
    for r in (await s.execute(
            select(*cols).where(Backtest.strategy == "lab",
                                Backtest.params["lab_ref"].astext.in_(refs),
                                Backtest.params["kind"].astext == "sviluppo")
            .order_by(Backtest.created_at))).all():
        dev[r.params["lab_ref"]] = _summary_row(r)  # the newest wins
    hold_ids = {r.holdout_backtest_id: r.ref for r in rows if r.holdout_backtest_id}
    hold: dict[str, dict | None] = {}
    if hold_ids:
        for r in (await s.execute(select(*cols).where(Backtest.id.in_(hold_ids)))).all():
            hold[hold_ids[r.id]] = _summary_row(r)
    return dev, hold


def _summary_row(r: Any) -> dict[str, Any] | None:
    return backtest_summary(SimpleNamespace(id=r.id, status=r.status, start=r.start, end=r.end,
                                            error=r.error, params=r.params,
                                            result={"metrics": r.metrics}))


async def _trial(s: Any, ref: str) -> dict[str, Any] | None:
    from smtrading.lab.prove import ultima_prova
    from smtrading.portfolios.models import Portfolio
    t = await ultima_prova(s, ref)
    if t is None:
        return None
    p = await s.get(Portfolio, t.portfolio_id)
    return {"portfolio_id": t.portfolio_id, "name": p.name if p else None, "since": t.iniziata_at,
            "ended_at": t.finita_at, "reason": t.motivo}


async def lab_views(session: Any, qs: Any, redis: Any, lab_ref: str | None = None, *,
                    portale: bool = True) -> tuple[list[dict[str, Any]], dict[str, LabState]]:
    """The strategies as get_lab_status shows them (newest first; one with ``lab_ref``) and
    the lifecycle of every lab strategy: the MCP tool and the portal («Sperimentatore»)
    read the same builder (`portale` False for the tool: without who answered for the real accounts)."""
    from smtrading.consensi import service as consensi
    s = session
    if lab_ref is not None:
        rows = [await get_lab_strategy(s, str(lab_ref))]
    else:
        rows = list(await s.scalars(
            select(LabStrategy).order_by(LabStrategy.created_at.desc(), LabStrategy.ref)))
    states = await lab_lifecycle(s)
    refs = [r.ref for r in rows]
    chosen = {r: states[r] for r in refs if r in states}
    today = datetime.now(ROME).date()
    crit = await lab_criteria(s, qs, chosen, today, redis=redis) if chosen else {}
    last = dict((await s.execute(
        select(LabSignal.ref, func.max(LabSignal.day)).where(LabSignal.ref.in_(refs))
        .group_by(LabSignal.ref))).all()) if refs else {}
    nights: dict[str, list[LabNight]] = {}
    if refs:
        for n in await s.scalars(select(LabNight).where(LabNight.ref.in_(refs))
                                 .order_by(LabNight.ref, LabNight.day.desc())):
            nights.setdefault(n.ref, []).append(n)
    dev, hold = await _runs(s, rows)
    trials = {r: await _trial(s, r) for r in refs}
    views = [strategy_view(r, states.get(r.ref), crit.get(r.ref), last.get(r.ref),
                           _bad_nights(nights.get(r.ref, [])),
                           development=dev.get(r.ref), holdout=hold.get(r.ref),
                           trial=trials.get(r.ref))
             for r in rows]
    for v in views:
        st = states.get(v["ref"])
        v["consenso"] = consensi.dto(await consensi.stato(s, v["ref"]), portale=portale) \
            if st is not None and st.real_asked else None
    return views, states


async def _status(ctx: ToolCtx, lab_ref: str | None) -> dict[str, Any]:
    views, states = await lab_views(ctx.session, ctx.qs, ctx.redis, lab_ref, portale=False)
    return {
        "strategies": views,
        "slots_free": slots_free(states),
        "attempts_this_month": await attempts_this_month(ctx.session, ctx.agent_id),
    }


def register(mcp: MCPServer) -> None:
    @mcp.tool(structured_output=False)
    async def run_lab_backtest(
        code: str, universe: list[str], description: str, from_date: str, to_date: str,
        sets: list[str] | None = None, macro_series: list[str] | None = None,
        warmup_days: int = 0, stop_pct: Num = None,
    ) -> CallToolResult:
        """Queue a development backtest of a lab strategy written as Python code:
        {lab_ref (LAB-n), backtest_id, status: "queued", attempts_this_month, warnings}; poll
        get_backtest (same result as run_backtest, plus the look-ahead / determinism checks:
        a code whose signals change when later data is cut, or between two identical runs, ends
        failed with the first day and symbol that differ). code: at most 100 KB, with a
        top-level `def signals(data) -> dict[str, list[str]]` returning, per universe symbol,
        "buy" / "sell" / "hold" for every trading day data.days(symbol); it runs with no
        network, pandas/numpy and smt_lab (SMTrading's indicators). data: universe,
        days(symbol), bars(symbol) (daily, indexed by day), the light sets as DataFrames
        (bars_1d, news, macro, sentiment, predictions, events, instruments, fundamentals_daily,
        sestante); bars_1m and ticks
        are read one symbol at a time: data.bars_1m(symbol), data.ticks(symbol) (only the last
        symbol stays in memory). Every row has known_at (UTC). The same code (same
        SHA-256) is the same strategy (its first declaration holds); every new code is one
        attempt of the month, which raises the CEO's approval bar. universe: 1-50 symbols
        traded together. description: plain Italian, 20-1000 characters. sets: bars_1d
        (always) plus bars_1m, ticks, news, macro (with macro_series), sentiment,
        predictions, events, fundamentals_daily (the fundamentals SMTrading keeps every night
        since 12/2026: market_cap, pe, eps, dividend_yield, high_52w, low_52w, currency, provider
        (finnhub or yahoo: they define pe and yield differently); known_at = when read), sestante (Sestante's forecast / regime / trend answers kept every
        night for the 300 most traded US stocks, answer as JSON text; known_at = when answered;
        none until switched on). warmup_days (0-2000): trading days of data before from_date.
        stop_pct: optional order stop in %, simulated the same way. Signals at day D's close
        execute at the next open, long only, 4000 EUR, the Laboratorio's fees. The last 12
        months are held out for run_lab_holdout: a period reaching them is shortened (see
        warnings), one inside them is refused."""
        args = audit_params({
            "code": code, "universe": universe, "description": description,
            "from_date": from_date, "to_date": to_date, "sets": sets,
            "macro_series": macro_series, "warmup_days": warmup_days, "stop_pct": stop_pct})

        async def fn(ctx: ToolCtx) -> Any:
            check_code(code)
            decl = parse_declaration({
                "universe": universe, "description": description,
                "sets": sets if sets is not None else ["bars_1d"],
                "macro_series": macro_series or [], "warmup_days": warmup_days,
                "stop_pct": stop_pct})
            start, end = _day(from_date, "from_date"), _day(to_date, "to_date")
            lab_period("sviluppo", start, end, datetime.now(ROME).date())  # refuse before saving
            ls = await create_lab_strategy(ctx.session, ctx.agent_id, code, decl)
            warnings: list[str] = []
            if ls.declaration != decl.as_json():
                warnings.append(f"stesso codice già registrato come {ls.ref}: vale la sua "
                                "dichiarazione di allora; per cambiarla serve un codice nuovo")
            bt = await enqueue_lab_backtest(ctx.session, ctx.agent_id, ls.ref, "sviluppo",
                                            start, end)
            return {"lab_ref": ls.ref, "backtest_id": bt.id, "status": bt.status.value,
                    "attempts_this_month": await attempts_this_month(ctx.session, ctx.agent_id),
                    "warnings": list(bt.params.get("warnings") or []) + warnings}

        return await run_tool("run_lab_backtest", args, fn)

    @mcp.tool(structured_output=False)
    async def run_lab_holdout(lab_ref: str) -> CallToolResult:
        """Queue the final run («prova finale») of one of your lab strategies on the
        held-out last 12 months: {lab_ref, backtest_id, status: "queued"}; poll get_backtest.
        Once per code: a second final run needs a new code (a new attempt). It needs a
        development run (run_lab_backtest) of the same code that completed, i.e. passed the
        look-ahead check. A final run that fails for a reason not of the code (data, the cage
        down, a timeout) can be asked again. Its result is the out-of-sample figure the CEO
        weighs and the promotion criteria compare with."""

        async def fn(ctx: ToolCtx) -> Any:
            if not isinstance(lab_ref, str) or not lab_ref.strip():
                raise _invalid("lab_ref", "lab_ref: il riferimento LAB-n della strategia")
            ls = await get_lab_strategy(ctx.session, lab_ref)
            # lock the row: two calls at once cannot both run the final run
            await ctx.session.refresh(ls, with_for_update=True)
            if ls.agent_id is not None and ls.agent_id != ctx.agent_id:
                raise SMTError(ErrorCode.FORBIDDEN,
                               f"{ls.ref} è di un altro agente: la prova finale la chiede chi "
                               "ha scritto il codice", {"field": "lab_ref"})
            bt = await enqueue_lab_backtest(ctx.session, ctx.agent_id, ls.ref, "holdout")
            return {"lab_ref": ls.ref, "backtest_id": bt.id, "status": bt.status.value,
                    "from_date": bt.start.date(), "to_date": bt.end.date()}

        return await run_tool("run_lab_holdout", {"lab_ref": lab_ref}, fn)

    @mcp.tool(structured_output=False)
    async def get_lab_status(lab_ref: str | None = None) -> CallToolResult:
        """The lab strategies (newest first; one with lab_ref) and the Laboratorio:
        {strategies: [{ref, status (in_prova: no CEO decision yet | sperimentale | new |
        new_reale | ritirata | respinta), active, over_cap (a 6th sperimentale: ignored),
        since, description, universe, sets, macro_series, warmup_days, stop_pct, sha256,
        created_at, last_backtest_id, holdout_backtest_id, criteria (once decided:
        {trading_days, closed_trades, net_pnl_eur, max_drawdown_pct, live_mean_per_trade,
        holdout_mean_per_trade, live_vs_holdout, met: {criterion: bool}, all_met, stale
        (60 trading days without meeting them), reale_ready, nights_without_signals}),
        last_signals_day (newest nightly signals), nights_without_signals, development and
        holdout (the newest development run and the hold-out run in short: {backtest_id,
        kind, status, from_date, to_date, metrics, error}, null when none), trial (the hidden
        portfolio where SMTrading alone runs a sperimentale strategy on its nightly signals,
        agents never trade it; the criteria are measured there from `since`: {portfolio_id,
        name, since, ended_at, reason}, null when none), consenso (only new_reale: the owner's
        answer for the real accounts, {stato: attesa | si | no, si_possibile, motivo, chiesto_at,
        deciso_at, importo_eur}. new_reale is the CEO's request: until «si», given by the owner
        in the portal and never by an agent, entries on real accounts are refused (FORBIDDEN) and
        it is used on the test portfolios like new. importo_eur: the most it may have open on all
        the real accounts together, positions and waiting buys; beyond it an entry is refused
        (RISK_LIMIT_EXCEEDED). Exits are never refused)}], slots_free
        (sperimentale places left of 5), attempts_this_month (your codes this month)}."""
        return await run_tool("get_lab_status", {"lab_ref": lab_ref},
                              lambda ctx: _status(ctx, lab_ref))

    @mcp.tool(structured_output=False)
    async def get_lab_code(lab_ref: str) -> CallToolResult:
        """The frozen code of a lab strategy: {ref, sha256, code}."""

        async def fn(ctx: ToolCtx) -> Any:
            if not isinstance(lab_ref, str) or not lab_ref.strip():
                raise _invalid("lab_ref", "lab_ref: il riferimento LAB-n della strategia")
            ls = await get_lab_strategy(ctx.session, lab_ref)
            return {"ref": ls.ref, "sha256": ls.sha256, "code": ls.code}

        return await run_tool("get_lab_code", {"lab_ref": lab_ref}, fn)
