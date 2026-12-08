"""get_trend_status: where a symbol stands against its 200-day average, from Sestante (read only).

Any symbol with daily bars (from SMTrading's own router). Sestante answers whether the last close is above the 200-day
average, how far, since how many days, and how many times the price crossed it in the last year.

Sestante's tests (T0-bg, T0-bh): being out when the index is below its 200-day average cut the drawdowns of the long
bear markets (US since 1930: maximum drawdown -33 % instead of -73 %; confirmed on 17 other markets), but it earns less
than the market, the advantage since 2010 is about zero and it gives no protection in fast crashes (1987, 2020). Context for
long positions only, never an order signal, not for shorts (there it works the other way: T0-bp, see get_short_check).

`SMT_NEUROGRAPH_URL` (as for get_forecast) must be set; unset or unreachable answers PROVIDER_UNAVAILABLE.
"""

from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.marketdata.indicators_service import fetch_bars
from smtrading.marketdata.types import Bar, Timeframe
from smtrading.mcp.instruments import ensure_instrument
from smtrading.mcp.neurograph_http import bars_payload, post_neurograph, unexpected_shape
from smtrading.mcp.runtime import ToolCtx, run_tool
from smtrading.mcp.tools_forecast import keep_versione, neurograph_base, neurograph_caller
from smtrading.mcp.tools_market import _router, _str

N_BARS = 500
MIN_BARS = 220
NOTE = ("Context for long positions only, never an order signal and not for shorts. Sestante's tests T0-bg/T0-bh: being "
        "out when an index is below its 200-day average cut drawdowns in long bear markets (US since 1930: -33 % instead "
        "of -73 %), but it earned less than the market, about zero advantage since 2010, and no protection in fast "
        "crashes (1987, 2020). Many crosses in the last year: no trend, the rule is often wrong.")


def trend_answer(sym: str, out: dict) -> dict:
    """Sestante's answer (Italian keys) as the tool's result (English keys); KeyError / TypeError / ValueError on an
    answer of another shape."""
    days = out["giorni_dall_incrocio"]
    return {"symbol": sym, "above_200d": bool(out["sopra"]), "distance_pct": float(out["distanza_pct"]),
            "ma200": float(out["media200"]), "days_since_cross": None if days is None else int(days),
            "days_observed": int(out["giorni_osservati"]), "crosses_last_year": int(out["incroci_ultimo_anno"]),
            "as_of": str(out["al"]), "note_it": str(out.get("nota") or ""), "note": NOTE}


async def _get_trend_status(ctx: ToolCtx, symbol: Any) -> dict:
    sym = _str(symbol, "symbol")
    await neurograph_base(ctx.session)
    await ensure_instrument(ctx, sym)
    bars = await fetch_bars(_router(ctx), sym, Timeframe.d1, N_BARS)
    return await trend_from_bars(ctx.session, sym, bars)


async def trend_from_bars(session: AsyncSession, sym: str, bars: list[Bar], *, caller: dict | None = None,
                          meta: dict | None = None) -> dict:
    """The answer of get_trend_status from daily bars already fetched (the tool and the lab's nightly snapshot, which
    names itself as `caller` and gets Sestante's «versione» in `meta`)."""
    await neurograph_base(session)
    if len(bars) < MIN_BARS:
        raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE, f"not enough bars for the trend status ({len(bars)} < {MIN_BARS})",
                       {"symbol": sym, "bars": len(bars)})
    payload = {"chiamante": caller or await neurograph_caller(session), "simbolo": sym, "timeframe": "1d",
               "barre": bars_payload(bars)}
    out = await post_neurograph(session, "tendenza", payload)
    keep_versione(meta, out)
    try:
        return trend_answer(sym, out)
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise unexpected_shape(exc) from exc


def register(mcp: MCPServer) -> None:
    @mcp.tool(structured_output=False)
    async def get_trend_status(symbol: str) -> CallToolResult:
        """Where a symbol stands against its 200-day average, from Sestante (500 daily bars, at least 220). Result:
        {symbol, above_200d, distance_pct, ma200, days_since_cross (null: no cross seen), days_observed,
        crosses_last_year, as_of, note_it (Sestante's own text, Italian), note}. Context for long positions only:
        in Sestante's tests T0-bg/T0-bh staying out below the average cut drawdowns in long bear markets but earned
        less than the market and did not protect in fast crashes. Never an order signal; not for shorts (use
        get_short_check). PROVIDER_UNAVAILABLE when Sestante is not configured or does not answer."""
        return await run_tool("get_trend_status", {"symbol": symbol}, lambda ctx: _get_trend_status(ctx, symbol))
