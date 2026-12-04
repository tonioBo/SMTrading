"""get_short_check: which shorts to avoid, from Sestante (read only, never blocks an order).

US and EU equities, daily bars from SMTrading's own router; Sestante answers with a light (green / yellow / red) and the
two dangers it checks: the stock's 21-day volatility against about 826 US and EU stocks today, and an earnings release
within 15 days.

Sestante's test (T0-bp): 750 thousand simulated 10-day shorts on 689 US and EU stocks since 2000. In the top volatility
quintile the losses over 15 % were 4.4 times more frequent (5.75 % against 1.31 %); with earnings within 15 days 2.2 times
(3.76 % against 1.74 %) and the stop was hit 4 times more often. The 200-day average is NOT a filter for shorts: it works
the other way (falling stocks are more volatile and rebound violently). The check removes the worst shorts, it never says
that a short will profit. Crypto not tested: refused.

`SMT_NEUROGRAPH_URL` (as for get_forecast) must be set; unset or unreachable answers PROVIDER_UNAVAILABLE.
"""

from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.instruments.service import canonical_symbol
from smtrading.marketdata.indicators_service import fetch_bars
from smtrading.marketdata.types import Timeframe
from smtrading.mcp.instruments import ensure_instrument
from smtrading.mcp.neurograph_http import bars_payload, post_neurograph, unexpected_shape
from smtrading.mcp.runtime import ToolCtx, run_tool
from smtrading.mcp.tools_forecast import neurograph_base, neurograph_caller
from smtrading.mcp.tools_market import _router, _str

N_BARS = 500
MIN_BARS = 70
CLASSES = (AssetClass.us_equity, AssetClass.eu_equity)
LIGHTS = {"verde": "green", "giallo": "yellow", "rosso": "red"}
DANGERS = {"volatilita": "volatility", "utili": "earnings"}
NOTE = ("Removes the worst shorts, never says a short will profit: green is not safe. Sestante's test T0-bp (750k "
        "simulated 10-day shorts, 689 US/EU stocks since 2000): top-quintile volatility made losses over 15 % 4.4x more "
        "frequent, earnings within 15 days 2.2x (and the stop was hit 4x more often). Do not use the 200-day average as a "
        "short filter: it works the other way. Information for your own evaluation, never an order signal.")


def _num(v: Any) -> float | None:
    return None if v is None else float(v)


def _threshold(v: Any) -> float | str | None:
    """A number, or Sestante's text as is (the earnings danger's is «15 giorni»)."""
    if v is None or isinstance(v, str):
        return v
    return float(v)


def short_answer(sym: str, out: dict) -> dict:
    """Sestante's answer (Italian keys) as the tool's result (English keys); KeyError / TypeError / ValueError on an
    answer of another shape."""
    light = LIGHTS[out["semaforo"]]
    dangers = [{"name": DANGERS.get(d["nome"], d["nome"]), "on": bool(d["acceso"]), "value": _num(d.get("valore")),
                "threshold": _threshold(d.get("soglia")), "why_it": str(d.get("perche") or "")}
               for d in out["pericoli"]]
    earnings = out.get("utili_entro_15_giorni")
    return {"symbol": sym, "light": light, "dangers": dangers,
            "vol21_pct": _num(out["volatilita21_pct"]), "vol_percentile": _num(out["percentile_volatilita"]),
            "stocks_compared": int(out["titoli_confronto"]),
            "earnings_within_15_days": None if earnings is None else str(earnings),
            "earnings_known": bool(out["utili_noti"]), "as_of": str(out["al"]),
            "note_it": str(out.get("nota") or ""), "note": NOTE}


async def _get_short_check(ctx: ToolCtx, symbol: Any) -> dict:
    sym = _str(symbol, "symbol")
    await neurograph_base(ctx.session)
    await ensure_instrument(ctx, sym)
    instr = await ctx.session.get(Instrument, canonical_symbol(sym))
    if instr is None or instr.asset_class not in CLASSES:
        raise SMTError(ErrorCode.INVALID_ORDER, "get_short_check answers for US and EU equities only",
                       {"field": "symbol", "symbol": sym})
    bars = await fetch_bars(_router(ctx), sym, Timeframe.d1, N_BARS)
    if len(bars) < MIN_BARS:
        raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE, f"not enough bars for the short check ({len(bars)} < {MIN_BARS})",
                       {"symbol": sym, "bars": len(bars)})
    payload = {"chiamante": await neurograph_caller(ctx.session), "simbolo": sym, "classe": instr.asset_class.value,
               "timeframe": "1d", "barre": bars_payload(bars)}
    out = await post_neurograph(ctx.session, "short", payload)
    try:
        return short_answer(sym, out)
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise unexpected_shape(exc) from exc


def register(mcp: MCPServer) -> None:
    @mcp.tool(structured_output=False)
    async def get_short_check(symbol: str) -> CallToolResult:
        """Before a short on a US or EU stock: the dangers Sestante's test T0-bp found behind the worst shorts, from
        500 daily bars. Result: {symbol, light (green|yellow|red), dangers: [{name (volatility|earnings), on, value,
        threshold, why_it}], vol21_pct, vol_percentile (0-1 among about 826 US/EU stocks today), stocks_compared,
        earnings_within_15_days (date or null), earnings_known, as_of, note_it, note}. why_it and note_it are
        Sestante's own texts (Italian). It removes the worst shorts, never says a short will profit; the 200-day
        average is not a short filter (get_trend_status is context for longs only). Information, never an order
        signal and never a block. INVALID_ORDER for other asset classes (crypto not tested); PROVIDER_UNAVAILABLE when
        Sestante is not configured or does not answer."""
        return await run_tool("get_short_check", {"symbol": symbol}, lambda ctx: _get_short_check(ctx, symbol))
