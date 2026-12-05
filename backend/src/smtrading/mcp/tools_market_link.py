"""get_market_link: how much a stock usually moves on a day when its market index makes a given move, from Sestante.

Conditional, never a forecast: the caller gives the index move (`index_move_pct`), Sestante answers with the usual move of
the stock on the same day and its 80 % range. The daily bars come from SMTrading's own router (as for get_forecast); the
index (S&P 500 for US equities, Euro Stoxx 50 for EU equities) from Sestante's archive, updated every evening.
Only US and EU equities, daily bars: on crypto Sestante's test was inconclusive, on forex it failed.

Sestante's test (T0-an2): a 250-day line on the index, with a range that widens with the size of the move. The 80 % range
held 80 % of the cases in 2011-2018 (data the method had never seen) and 77 % (US) and 81 % (EU) in June-November 2026, 82-84 %
on the days of a large move; those were few in 2026 (14 US, 6 EU), and there the stocks moved about 14 % less than expected.

`SMT_NEUROGRAPH_URL` (as for get_forecast) must be set; unset or unreachable answers PROVIDER_UNAVAILABLE.
"""

from decimal import Decimal
from typing import Any

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.instruments.service import canonical_symbol
from smtrading.marketdata.indicators_service import fetch_bars
from smtrading.marketdata.types import Timeframe
from smtrading.mcp.dto import parse_decimal
from smtrading.mcp.instruments import ensure_instrument
from smtrading.mcp.runtime import ToolCtx, run_tool
from smtrading.mcp.tools_forecast import neurograph_base, neurograph_caller, sestante_headers
from smtrading.mcp.tools_market import _router, _str

N_BARS = 320  # Sestante uses the last 250 days in common with the index
MIN_BARS = 260
MIN_MOVE, MAX_MOVE = Decimal("0.01"), Decimal(15)
CLASSES = (AssetClass.us_equity, AssetClass.eu_equity)
NOTE = ("How much this stock usually moves if its index makes that move on the same day. It does not forecast the index, gives no "
        "direction and is never a signal: for sizing and for telling the stock's own move from the market's. With a low market_share "
        "the stock moves mostly on its own and the expected move says little; extrapolated = the index made no such move in the 250 "
        "days used.")


def _move(v: Any) -> Decimal:
    m = parse_decimal(v, "index_move_pct")
    if m is None or not m.is_finite() or not MIN_MOVE <= abs(m) <= MAX_MOVE:
        raise SMTError(ErrorCode.INVALID_ORDER, f"index_move_pct must be a move in percent, from ±{MIN_MOVE} to ±{MAX_MOVE}",
                       {"field": "index_move_pct"})
    return m


async def _get_market_link(ctx: ToolCtx, symbol: Any, index_move_pct: Any) -> dict:
    sym = _str(symbol, "symbol")
    move = _move(index_move_pct)
    ng = await neurograph_base(ctx.session)
    await ensure_instrument(ctx, sym)
    instr = await ctx.session.get(Instrument, canonical_symbol(sym))
    if instr is None or instr.asset_class not in CLASSES:
        raise SMTError(ErrorCode.INVALID_ORDER, "get_market_link answers for US and EU equities only",
                       {"field": "symbol", "symbol": sym})
    bars = await fetch_bars(_router(ctx), sym, Timeframe.d1, N_BARS)
    if len(bars) < MIN_BARS:
        raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE, f"not enough bars for the market link ({len(bars)} < {MIN_BARS})",
                       {"symbol": sym, "bars": len(bars)})
    payload = {"chiamante": await neurograph_caller(ctx.session), "simbolo": sym, "classe": instr.asset_class.value,
               "timeframe": "1d", "movimento_pct": float(move),
               "barre": [{"t": b.ts.isoformat(), "o": float(b.open), "h": float(b.high), "l": float(b.low),
                          "c": float(b.close)} for b in bars]}
    try:
        async with httpx.AsyncClient(timeout=ng.timeout_strumenti) as client:
            r = await client.post(f"{ng.serie.rstrip('/')}/legame", json=payload, headers=sestante_headers())
        r.raise_for_status()
        out = r.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE, f"Sestante did not answer: {type(exc).__name__}") from exc
    try:
        low, high = out["fascia80_pct"]
        return {"symbol": sym, "index": str(out["indice"]), "index_move_pct": float(move), "expected_pct": float(out["atteso_pct"]),
                "range80_pct": [float(low), float(high)], "beta": float(out["beta"]), "market_share": float(out["quota_mercato"]),
                "index_move_sigma": float(out["z"]), "largest_index_move_seen_pct": float(out["massimo_visto_pct"]),
                "extrapolated": bool(out["estrapolato"]), "days_used": int(out["giorni_usati"]), "as_of": str(out["al"]),
                "note": NOTE}
    except (KeyError, TypeError, ValueError) as exc:  # an answer of an unexpected shape
        raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE,
                       f"Sestante answered in an unexpected shape: {type(exc).__name__}") from exc


def register(mcp: MCPServer) -> None:
    @mcp.tool(structured_output=False)
    async def get_market_link(symbol: str, index_move_pct: float | str) -> CallToolResult:
        """How much a US or EU stock usually moves on a day when its index (S&P 500 / Euro Stoxx 50) moves by
        index_move_pct percent (e.g. -2), from Sestante. Conditional, never a forecast of the index or of a direction.
        Result: {symbol, index, index_move_pct, expected_pct, range80_pct: [low, high], beta, market_share (0-1: how much
        of the stock's daily moves is the market), index_move_sigma, largest_index_move_seen_pct, extrapolated, days_used,
        as_of, note}. INVALID_ORDER for other asset classes or a move outside ±0.01..±15; PROVIDER_UNAVAILABLE when
        Sestante is not configured or does not answer."""
        params = {"symbol": symbol, "index_move_pct": index_move_pct}
        return await run_tool("get_market_link", params, lambda ctx: _get_market_link(ctx, symbol, index_move_pct))
