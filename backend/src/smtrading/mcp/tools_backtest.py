"""Backtest tools: run_backtest, get_backtest, list_backtests.

A backtest is a pure simulation of a long-only strategy on historical bars; it never
touches portfolios, orders or brokers. It is queued and run by the worker. Another agent's
backtest is FORBIDDEN. With portfolio_id the portfolio's fee schedule is used and `read`
permission on it is required. No caps on backtests queued per agent, symbols or period
(03/12/2026): only a timeout per run (`backtest.runner.TIMEOUT_S`).
"""

from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult
from sqlalchemy import select

from smtrading.agents.service import require_permission
from smtrading.backtest.models import Backtest
from smtrading.backtest.runner import enqueue_backtest
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.mcp.dto import parse_decimal, parse_int, parse_ts, parse_uuid
from smtrading.mcp.instruments import ensure_instruments
from smtrading.mcp.runtime import ToolCtx, run_tool

Num = str | int | float | None
STATUSES = ("queued", "running", "completed", "failed")


def _invalid(field: str, message: str) -> SMTError:
    return SMTError(ErrorCode.INVALID_ORDER, message, {"field": field})


def _view(bt: Backtest, *, full: bool) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": bt.id, "strategy": bt.strategy, "symbols": bt.symbols,
        "timeframe": bt.timeframe, "from_date": bt.start, "to_date": bt.end,
        "initial_cash": bt.initial_cash, "params": bt.params, "portfolio_id": bt.portfolio_id,
        "status": bt.status.value, "warnings": bt.warnings, "error": bt.error,
        "created_at": bt.created_at, "started_at": bt.started_at,
        "finished_at": bt.finished_at,
    }
    if full:
        out["result"] = bt.result
    else:
        out["metrics"] = (bt.result or {}).get("metrics")
    return out


def register(mcp: MCPServer) -> None:
    @mcp.tool(structured_output=False)
    async def run_backtest(
        strategy: str, symbols: list[str], from_date: str, to_date: str,
        timeframe: str = "1d", initial_cash: Num = "10000", params: dict | None = None,
        portfolio_id: str | None = None, slippage_bps: int | None = None,
        close_at_session_end: bool | None = None,
    ) -> CallToolResult:
        """Queue a backtest of a long-only strategy (pure simulation, no orders):
        {backtest_id, status: "queued"}; poll get_backtest. strategy: sma_cross
        (fast=20, slow=50) | rsi_reversion (period=14, buy_below=30, sell_above=70) | breakout
        (lookback=20, exit_lookback=10) | momentum (lookback=63, skip=0, enter_above=0,
        exit_below=0: ROC % of the close `skip` bars ago over `lookback` bars; buy above
        enter_above, sell below exit_below) | donchian (entry=20, exit=10: close above the
        entry-bar high / below the exit-bar low; optional atr_stop=k: also sell below the
        entry-bar highest high minus k x ATR) | bollinger (period=20, k=2, exit_k=0: buy
        under SMA - k sd, sell over SMA + exit_k sd) | keltner (period=20, k=2,
        atr_period=14: buy over EMA + k ATR, sell under the EMA) | macd_cross (fast=12,
        slow=26, signal=9: MACD line crossing its signal line) | volume_breakout
        (lookback=20, exit_lookback=10, vol_period=20, vol_mult=1.5: breakout only on
        volume over vol_mult x the previous vol_period average) | stochastic (period=14,
        smooth=3, buy_below=20, sell_above=80) | ibs (buy_below=20, sell_above=80: (close -
        low) / (high - low) x 100) | down_streak (days=3: buy after `days` lower closes in
        a row, sell on a close over the previous high) | high_52w (lookback=252,
        enter_within=5, exit_within=15: % under the highest high) | supertrend
        (atr_period=10, k=3: trend turning up / down) | turn_of_month (before=2, after=3:
        buy with fewer than `before` weekdays left in the month, sell from the `after`-th
        weekday) | buy_and_hold. Every strategy but buy_and_hold accepts sma_filter=n (buy
        only while the close is above SMA n), max_atr_pct (skip entries when ATR is above
        that % of the close) and atr_period (14). Signals use the bar's close and execute at the
        next bar's open with slippage; cash is split equally between symbols. With
        portfolio_id (read permission) the portfolio's fees apply, else the global rule.
        Slippage: slippage_bps, else the portfolio's, else 5 bps.
        close_at_session_end (intraday bars on exchanges with a calendar; default: true
        when portfolio_id is an intraday portfolio, else false): every open position is
        sold at the close of the last bar ending at or before the session close minus the
        portfolio's safety-close minutes (half days and holidays included) and no buy
        happens after it in the same session, as SMTrading does live for intraday
        portfolios; such exits count in metrics.session_closes. No cap on queued
        backtests, symbols or period; a run over the time limit ends failed ("timeout")."""
        args = {"strategy": strategy, "symbols": symbols, "timeframe": timeframe,
                "from_date": from_date, "to_date": to_date, "initial_cash": initial_cash,
                "params": params, "portfolio_id": portfolio_id,
                "slippage_bps": slippage_bps, "close_at_session_end": close_at_session_end}

        async def fn(ctx: ToolCtx) -> Any:
            if not isinstance(strategy, str):
                raise _invalid("strategy", "strategy must be a string")
            if not isinstance(symbols, list):
                raise _invalid("symbols", "symbols must be a list of symbols")
            if not isinstance(timeframe, str):
                raise _invalid("timeframe", "timeframe must be a string")
            start, end = parse_ts(from_date, "from_date"), parse_ts(to_date, "to_date")
            if start is None or end is None:
                raise _invalid("from_date", "from_date and to_date are required")
            cash = parse_decimal(initial_cash, "initial_cash")
            if cash is None:
                raise _invalid("initial_cash", "initial_cash is required")
            pid = parse_uuid(portfolio_id, "portfolio_id")
            if pid is not None:
                await require_permission(ctx.session, ctx.agent_id, pid, "read")
            await ensure_instruments(ctx, symbols)
            bt = await enqueue_backtest(
                ctx.session, ctx.agent_id, strategy=strategy, symbols=symbols,
                timeframe=timeframe, start=start, end=end, initial_cash=cash,
                params={**(params or {}), **({} if slippage_bps is None else {"slippage_bps": slippage_bps})},
                portfolio_id=pid, close_at_session_end=close_at_session_end,
            )
            return {"backtest_id": bt.id, "status": bt.status.value}

        return await run_tool("run_backtest", args, fn)

    @mcp.tool(structured_output=False)
    async def get_backtest(backtest_id: str) -> CallToolResult:
        """Status and result of one of the agent's backtests. result (when completed):
        {metrics: {total_return_pct, cagr_pct, max_drawdown_pct, sharpe, win_rate_pct,
        trades, exposure_pct, session_closes when close_at_session_end}, equity: [{ts,
        equity}] (at most 1000 points), trades: [{symbol, entry_ts, entry_price, exit_ts,
        exit_price, qty, pnl, fees, exit (signal | session_close) when
        close_at_session_end}], warnings}. A failed backtest has `error`."""

        async def fn(ctx: ToolCtx) -> Any:
            bid = parse_uuid(backtest_id, "backtest_id")
            if bid is None:
                raise _invalid("backtest_id", "backtest_id is required")
            bt = await ctx.session.get(Backtest, bid)
            if bt is None:
                raise SMTError(ErrorCode.NOT_FOUND, "backtest not found",
                               {"backtest_id": str(bid)})
            if bt.agent_id != ctx.agent_id:
                raise SMTError(ErrorCode.FORBIDDEN, "backtest belongs to another agent")
            return _view(bt, full=True)

        return await run_tool("get_backtest", {"backtest_id": backtest_id}, fn)

    @mcp.tool(structured_output=False)
    async def list_backtests(status: str | None = None, limit: int = 20) -> CallToolResult:
        """The agent's backtests, newest first, without equity curve and trades (use
        get_backtest); `metrics` is set once completed. status: queued | running |
        completed | failed; limit 1-100 (default 20)."""

        async def fn(ctx: ToolCtx) -> Any:
            if status is not None and status not in STATUSES:
                raise _invalid("status", f"status must be one of {list(STATUSES)}")
            n = parse_int(limit, "limit", 1, 100) or 20
            q = select(Backtest).where(Backtest.agent_id == ctx.agent_id)
            if status is not None:
                q = q.where(Backtest.status == status)
            rows = (await ctx.session.execute(
                q.order_by(Backtest.created_at.desc(), Backtest.id).limit(n)
            )).scalars().all()
            return [_view(b, full=False) for b in rows]

        return await run_tool("list_backtests", {"status": status, "limit": limit}, fn)
