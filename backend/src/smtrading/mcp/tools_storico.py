"""Price history tools (smtrading.storico): get_price_history, get_ticks.

Read only, from SMTrading's own database: no provider is called (what is not stored is not there). Same class as the
other market data reads: a valid agent (run_tool), no portfolio permission. Numbers are strings for exact precision.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.common.money import decimal_to_str
from smtrading.instruments.service import canonical_symbol, get_instrument
from smtrading.mcp.dto import parse_int, parse_ts
from smtrading.mcp.runtime import ToolCtx, run_tool
from smtrading.storico import store

MAX_ROWS = 5000
DEFAULT_ROWS = 1000
MAX_TICKS_WINDOW = timedelta(minutes=60)
DEFAULT_TICKS_WINDOW = timedelta(minutes=15)
DEFAULT_SPAN = {"1m": timedelta(days=1), "1d": timedelta(days=365)}


def _invalid(field: str, message: str) -> SMTError:
    return SMTError(ErrorCode.INVALID_ORDER, message, {"field": field})


def _num(v: Any) -> str | None:
    return None if v is None else decimal_to_str(v)


async def _symbol(ctx: ToolCtx, symbol: Any) -> str:
    if not isinstance(symbol, str) or not symbol.strip():
        raise _invalid("symbol", "symbol must be a non-empty string")
    inst = await get_instrument(ctx.session, canonical_symbol(symbol))
    return inst.symbol


def _range(from_ts: Any, to_ts: Any, default: timedelta) -> tuple[datetime, datetime]:
    end = parse_ts(to_ts, "to_ts") or datetime.now(UTC)
    start = parse_ts(from_ts, "from_ts") or end - default
    if start >= end:
        raise _invalid("from_ts", "from_ts must be before to_ts")
    return start.astimezone(UTC), end.astimezone(UTC)


async def _price_history(ctx: ToolCtx, symbol: Any, timeframe: Any, from_ts: Any, to_ts: Any, limit: Any) -> dict:
    if timeframe not in store.KINDS:
        raise _invalid("timeframe", "timeframe must be 1m or 1d")
    sym = await _symbol(ctx, symbol)
    start, end = _range(from_ts, to_ts, DEFAULT_SPAN[timeframe])
    n = parse_int(limit, "limit", 1, MAX_ROWS) or DEFAULT_ROWS
    rows = await store.read_bar_rows(ctx.session, sym, timeframe, start, end, limit=n + 1)
    bars = []
    for r in rows[:n]:
        b = {"ts": r.ts.isoformat(), "open": _num(r.open), "high": _num(r.high), "low": _num(r.low),
             "close": _num(r.close), "volume": _num(r.volume), "provider": r.provider}
        if timeframe == "1d":
            b["day"] = r.day.isoformat()
        bars.append(b)
    return {"symbol": sym, "timeframe": timeframe, "from": start.isoformat(), "to": end.isoformat(),
            "bars": bars, "truncated": len(rows) > n}


async def _ticks(ctx: ToolCtx, symbol: Any, from_ts: Any, to_ts: Any, limit: Any) -> dict:
    sym = await _symbol(ctx, symbol)
    start, end = _range(from_ts, to_ts, DEFAULT_TICKS_WINDOW)
    if end - start > MAX_TICKS_WINDOW:
        raise _invalid("from_ts", "the window is at most 60 minutes")
    n = parse_int(limit, "limit", 1, MAX_ROWS) or DEFAULT_ROWS
    rows = await store.read_ticks(ctx.session, sym, start, end, n + 1)
    ticks = [{"ts": r.ts.isoformat(), "bid": _num(r.bid), "ask": _num(r.ask), "last": _num(r.last),
              "volume": _num(r.volume), "provider": r.provider} for r in rows[:n]]
    return {"symbol": sym, "from": start.isoformat(), "to": end.isoformat(), "ticks": ticks,
            "truncated": len(rows) > n}


def register(mcp: MCPServer) -> None:
    @mcp.tool(structured_output=False)
    async def get_price_history(
        symbol: str, timeframe: str, from_ts: str | None = None, to_ts: str | None = None,
        limit: int | str | None = DEFAULT_ROWS,
    ) -> CallToolResult:
        """Stored price history from SMTrading's own database (no provider is called), oldest first, at most
        `limit` rows (max 5000; `truncated` true when more exist). timeframe: 1m | 1d. Defaults: to_ts=now,
        from_ts=1 day back (1m) or 365 days back (1d). Each bar: ts, open, high, low, close, volume, provider (1d
        also `day`, the trading day). Bars with provider "ticks" were built from the collected quotes (no volume).
        History: up to 10 years of daily bars and 1 year of minute bars, filled at night. Timestamps ISO 8601,
        numbers as strings. Read only."""
        params = {"symbol": symbol, "timeframe": timeframe, "from_ts": from_ts, "to_ts": to_ts, "limit": limit}
        return await run_tool("get_price_history", params,
                              lambda ctx: _price_history(ctx, symbol, timeframe, from_ts, to_ts, limit))

    @mcp.tool(structured_output=False)
    async def get_ticks(
        symbol: str, from_ts: str | None = None, to_ts: str | None = None, limit: int | str | None = DEFAULT_ROWS,
    ) -> CallToolResult:
        """Every quote SMTrading received for a symbol (bid, ask, last, volume when known, provider), from its own
        database, oldest first; a quote equal to the previous one is not stored. Window at most 60 minutes
        (default: the last 15), at most `limit` rows (max 5000; `truncated` true when more exist). Timestamps ISO
        8601, numbers as strings. Read only."""
        params = {"symbol": symbol, "from_ts": from_ts, "to_ts": to_ts, "limit": limit}
        return await run_tool("get_ticks", params, lambda ctx: _ticks(ctx, symbol, from_ts, to_ts, limit))
