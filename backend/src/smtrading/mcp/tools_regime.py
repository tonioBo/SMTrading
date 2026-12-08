"""get_regime: the risk context of a symbol right now, from Sestante's «serie» compartment. A description, never a forecast.

The bars come from SMTrading's own router (as for get_forecast). Sestante answers with:
- volatility: the expected volatility over `horizon` bars (the same model as get_forecast) and its percentile among the
  symbol's recent volatility in the bars sent (20-bar standard deviation, scaled to the horizon), with a level
  low / normal / high at the terciles;
- movement: the return of the last 20 and 60 bars, the distance from the 20- and 252-bar high, the position in the
  252-bar range (0 = at the low, 1 = at the high);
- together (daily bars only): how much the symbol's asset class is moving together (average pairwise correlation of the
  catalog over the last 20 sessions, from Sestante's archive) and its percentile over two years;
- events in the horizon (earnings, Fed, ECB, US CPI, US jobs);
- open_gap (EU equities, daily bars): the expected gap of the European index at the next open from the US session of the
  same day (Sestante's T0-a: correlation 0.46 between the US session and the next European opening gap). It happens
  before the open, so it cannot be traded: it is context for orders placed before the open.

Sestante's tests (T0-r ... T0-r7) found no regime that improves the choice of strategies after costs, so get_regime
does not choose one: it describes the risk of now. The level of volatility matches what follows (Sestante: «high»
1.92 % average daily move over the next 5 days, «normal» 1.44 %, «low» 1.10 %).

`SMT_NEUROGRAPH_URL` (as for get_forecast) must be set; unset or unreachable answers PROVIDER_UNAVAILABLE.
"""

from typing import Any

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.instruments.models import Instrument
from smtrading.instruments.service import canonical_symbol
from smtrading.marketdata.indicators_service import fetch_bars
from smtrading.marketdata.types import Bar, Timeframe
from smtrading.mcp.instruments import ensure_instrument
from smtrading.mcp.runtime import ToolCtx, run_tool
from smtrading.mcp.tools_forecast import (
    MAX_HORIZON,
    N_BARS,
    _events,
    check_bars,
    keep_versione,
    neurograph_base,
    neurograph_caller,
    sestante_headers,
    sestante_unavailable,
)
from smtrading.mcp.tools_market import _int, _router, _str, _timeframe

_LEVEL = {"bassa": "low", "normale": "normal", "alta": "high", None: None}


def _num(x: Any) -> float | None:
    return None if x is None else float(x)


async def _get_regime(ctx: ToolCtx, symbol: Any, timeframe: Any, horizon: Any) -> dict:
    sym = _str(symbol, "symbol")
    tf = _timeframe(timeframe)
    h = _int(horizon, "horizon", 5, MAX_HORIZON)
    await neurograph_base(ctx.session)
    await ensure_instrument(ctx, sym)
    bars = await fetch_bars(_router(ctx), sym, tf, N_BARS)
    return await regime_from_bars(ctx.session, sym, tf, h, bars)


async def regime_from_bars(session: AsyncSession, sym: str, tf: Timeframe, h: int, bars: list[Bar], *,
                           caller: dict | None = None, meta: dict | None = None) -> dict:
    """The answer of get_regime from bars already fetched (the tool, the portal's «Sestante» page and the lab's
    nightly snapshot, which names itself as `caller` and gets Sestante's «versione» in `meta`)."""
    ng = await neurograph_base(session)
    check_bars(sym, bars, "the regime")
    instr = await session.get(Instrument, canonical_symbol(sym))
    payload = {"chiamante": caller or await neurograph_caller(session),
               "simbolo": sym, "classe": instr.asset_class.value if instr else "", "timeframe": tf.value, "h": h,
               "barre": [{"t": b.ts.isoformat(), "o": float(b.open), "h": float(b.high), "l": float(b.low),
                          "c": float(b.close)} for b in bars]}
    try:
        async with httpx.AsyncClient(timeout=ng.timeout_strumenti) as client:
            r = await client.post(f"{ng.serie.rstrip('/')}/regime", json=payload, headers=sestante_headers())
        r.raise_for_status()
        out = r.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise sestante_unavailable(exc) from exc
    keep_versione(meta, out)
    try:
        v, m = out["volatilita"], out["movimento"]
        res: dict[str, Any] = {
            "symbol": sym, "timeframe": tf.value, "horizon": h, "as_of": bars[-1].ts, "model": out.get("modello"),
            "volatility": {"sigma_pct": _num(v["sigma_h_pct"]), "recent_pct": _num(v.get("recente_h_pct")),
                           "percentile": _num(v.get("percentile")), "level": _LEVEL[v.get("livello")],
                           "history_bars": int(v["storia_barre"])},
            "movement": {"return_20_pct": _num(m.get("rend_20_pct")), "return_60_pct": _num(m.get("rend_60_pct")),
                         "from_high_20_pct": _num(m["dal_massimo_20_pct"]), "from_high_252_pct": _num(m["dal_massimo_252_pct"]),
                         "position_252": _num(m.get("posizione_252")), "bars_used": int(m["barre_usate"])},
            "together": None, "events": _events(out), "open_gap": None,
        }
        t = out.get("insieme")
        if t:
            res["together"] = {"avg_correlation_20": _num(t["correlazione_media_20"]), "percentile": _num(t["percentile"]),
                               "level": _LEVEL[t["livello"]], "symbols": int(t["titoli"]), "as_of": t["al"]}
        g = out.get("apertura")
        if g:
            res["open_gap"] = ({"available": True, "us_session": g["giornata_usa"], "us_session_pct": _num(g["giornata_usa_pct"]),
                                "expected_eu_index_gap_pct": _num(g["salto_atteso_indice_ue_pct"]),
                                "historical_correlation": _num(g["correlazione_storica"])}
                               if g.get("disponibile") else {"available": False, "reason": g.get("motivo")})
    except (KeyError, TypeError, ValueError) as exc:  # an answer of an unexpected shape
        raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE,
                       f"Sestante answered in an unexpected shape: {type(exc).__name__}") from exc
    res["note"] = ("A description of the risk right now, not a forecast: it gives no direction and chooses no strategy "
                   "(Sestante tested 14 ways of choosing strategies by regime: none helped after costs). Use the "
                   "volatility level and how much the class moves together for sizing and for how tight stops can be."
                   + (" open_gap is the expected gap of the European index at the open: it happens before the open and "
                      "cannot be traded." if res["open_gap"] else ""))
    return res


def register(mcp: MCPServer) -> None:
    @mcp.tool(structured_output=False)
    async def get_regime(symbol: str, timeframe: str = "1d", horizon: int | str | None = 5) -> CallToolResult:
        """Risk context of a symbol right now, from Sestante: a description, never a forecast or a strategy
        choice. Result: {symbol, timeframe, horizon, as_of, model, volatility: {sigma_pct, recent_pct, percentile,
        level low|normal|high}, movement: {return_20_pct, return_60_pct, from_high_20_pct, from_high_252_pct,
        position_252}, together: {avg_correlation_20, percentile, level} of the asset class (daily bars), events,
        open_gap (EU equities: expected index gap at the next open from the US session, not tradable), note}.
        PROVIDER_UNAVAILABLE when Sestante is not configured or does not answer."""
        params = {"symbol": symbol, "timeframe": timeframe, "horizon": horizon}
        return await run_tool("get_regime", params, lambda ctx: _get_regime(ctx, symbol, timeframe, horizon))
