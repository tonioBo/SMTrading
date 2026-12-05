"""get_bracket_odds: how often a bracket (stop and target) is hit first, from Sestante's «serie» compartment.

The bars come from SMTrading's own router (as for get_forecast); Sestante builds the same risk range as get_forecast
(HAR plus the scheduled events on daily bars for equities and forex, GARCH-t for crypto and other timeframes), then
simulates driftless price paths step by step (Student-t increments, sub-steps and a Brownian bridge between them, so a
level touched between two sampled instants counts) and reports which level is touched first. Sestante's test (T0-h)
measures the calibration on SMTrading's catalog against the plain historical frequencies for the same ATR distances.

No direction and no drift: the odds come only from the distances and the expected volatility (a closer stop is touched
more often). It is a risk measure for choosing stop and target distances and for sizing; it never justifies an order.

`cost_bp` (optional, 0-200 basis points per side) is sent as «costo_pb»; without it Sestante counts its default of 10 bp
per side, high for large US stocks: Sestante measured about 1 bp per side plus the slippage on the Nasdaq-100 (T0-k).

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
from smtrading.mcp.dto import parse_decimal
from smtrading.mcp.instruments import ensure_instrument
from smtrading.mcp.runtime import ToolCtx, run_tool
from smtrading.mcp.tools_forecast import (
    MAX_HORIZON,
    N_BARS,
    _events,
    check_bars,
    neurograph_base,
    neurograph_caller,
    sestante_headers,
)
from smtrading.mcp.tools_market import _int, _router, _str, _timeframe


def _price(x: Any, name: str) -> float:
    try:
        v = float(str(x))
    except (TypeError, ValueError) as exc:
        raise SMTError(ErrorCode.INVALID_ORDER, f"{name} must be a price", {name: x}) from exc
    if not v > 0:
        raise SMTError(ErrorCode.INVALID_ORDER, f"{name} must be positive", {name: x})
    return v


MAX_COST_BP = 200


def _cost_bp(v: Any) -> float | None:
    """The cost per side in basis points (0-MAX_COST_BP), None when not given."""
    if v is None or v == "":
        return None
    d = parse_decimal(v, "cost_bp")
    if d is None or not 0 <= d <= MAX_COST_BP:
        raise SMTError(ErrorCode.INVALID_ORDER, f"cost_bp must be a cost per side in basis points, from 0 to {MAX_COST_BP}",
                       {"field": "cost_bp"})
    return float(d)


async def _get_bracket_odds(ctx: ToolCtx, symbol: Any, side: Any, stop: Any, target: Any, entry: Any,
                            timeframe: Any, horizon: Any, cost_bp: Any = None) -> dict:
    sym = _str(symbol, "symbol")
    tf = _timeframe(timeframe)
    h = _int(horizon, "horizon", 10, MAX_HORIZON)
    sd = _str(side, "side").lower()
    if sd not in ("buy", "sell", "long", "short"):
        raise SMTError(ErrorCode.INVALID_ORDER, "side must be buy or sell", {"side": side})
    long = sd in ("buy", "long")
    stop_p, target_p = _price(stop, "stop"), _price(target, "target")
    entry_p = _price(entry, "entry") if entry not in (None, "") else None
    cost = _cost_bp(cost_bp)
    await neurograph_base(ctx.session)
    await ensure_instrument(ctx, sym)
    bars = await fetch_bars(_router(ctx), sym, tf, N_BARS)
    return await bracket_from_bars(ctx.session, sym, tf, h, long, stop_p, target_p, entry_p, bars, cost_bp=cost)


async def bracket_from_bars(session: AsyncSession, sym: str, tf: Timeframe, h: int, long: bool, stop_p: float,
                            target_p: float, entry_p: float | None, bars: list[Bar], *,
                            cost_bp: float | None = None) -> dict:
    """The answer of get_bracket_odds from bars already fetched (the tool and the portal's «Sestante» page);
    entry None is the last close; cost_bp None leaves Sestante's default cost (10 bp per side)."""
    ng = await neurograph_base(session)
    check_bars(sym, bars, "the odds")
    sd = "buy" if long else "sell"
    entry_p = float(bars[-1].close) if entry_p is None else entry_p
    if long and not stop_p < entry_p < target_p or not long and not target_p < entry_p < stop_p:
        raise SMTError(ErrorCode.INVALID_ORDER,
                       "a buy needs stop < entry < target, a sell target < entry < stop",
                       {"side": sd, "entry": f"{entry_p:.6g}", "stop": f"{stop_p:.6g}", "target": f"{target_p:.6g}"})
    instr = await session.get(Instrument, canonical_symbol(sym))
    payload = {"chiamante": await neurograph_caller(session),
               "simbolo": sym, "classe": instr.asset_class.value if instr else "", "timeframe": tf.value, "h": h,
               "lato": "long" if long else "short", "stop": stop_p, "obiettivo": target_p, "entrata": entry_p,
               "barre": [{"t": b.ts.isoformat(), "o": float(b.open), "h": float(b.high), "l": float(b.low),
                          "c": float(b.close)} for b in bars]}
    if cost_bp is not None:
        payload["costo_pb"] = cost_bp
    try:
        async with httpx.AsyncClient(timeout=ng.timeout_strumenti) as client:
            r = await client.post(f"{ng.serie.rstrip('/')}/bracket", json=payload, headers=sestante_headers())
        r.raise_for_status()
        out = r.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE, f"Sestante did not answer: {type(exc).__name__}") from exc
    try:
        p_t, p_s, p_n = (float(out[k]) for k in ("p_obiettivo", "p_stop", "p_nessuno"))
        res = {
            "symbol": sym, "timeframe": tf.value, "horizon": h, "side": "buy" if long else "sell",
            "as_of": bars[-1].ts, "entry": f"{entry_p:.6g}", "stop": f"{stop_p:.6g}", "target": f"{target_p:.6g}",
            "model": out["modello"],
            "p_target_first": f"{p_t:.3f}", "p_stop_first": f"{p_s:.3f}", "p_neither": f"{p_n:.3f}",
            "avg_bars_to_exit": f"{float(out['barre_medie_uscita']):.1f}",
            "gain_pct": f"{float(out['guadagno_pct']):.2f}", "loss_pct": f"{float(out['perdita_pct']):.2f}",
            "expected_pct_after_costs": f"{float(out['risultato_atteso_pct']):.2f}",
            "events": _events(out),
        }
        if cost_bp is not None:
            res["cost_bp_per_side"] = cost_bp
    except (KeyError, TypeError, ValueError) as exc:  # an answer of an unexpected shape
        raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE,
                       f"Sestante answered in an unexpected shape: {type(exc).__name__}") from exc
    res["note"] = ("Odds from the distances and the expected volatility only: no drift, no direction. Out of 100 "
                   f"similar brackets about {round(100 * p_t)} would reach the target first and {round(100 * p_s)} "
                   "the stop. Use it to compare stop and target distances and for sizing; it never justifies an order"
                   " by itself." + (" Scheduled events inside the horizon (see `events`) are in the volatility."
                                    if res["events"] else ""))
    return res


def register(mcp: MCPServer) -> None:
    @mcp.tool(structured_output=False)
    async def get_bracket_odds(symbol: str, side: str, stop: str | float, target: str | float,
                               entry: str | float | None = None, timeframe: str = "1d",
                               horizon: int | str | None = 10,
                               cost_bp: float | str | None = None) -> CallToolResult:
        """Odds that a bracket hits its target or its stop first within `horizon` bars (1-20,
        default 10), from Sestante: the same risk range as get_forecast, with simulated
        driftless price paths. side buy|sell; entry defaults to the last close. Result: {symbol,
        side, entry, stop, target, model, p_target_first, p_stop_first, p_neither,
        avg_bars_to_exit, gain_pct, loss_pct, expected_pct_after_costs, events, note}. A risk
        measure for choosing distances and sizing, no direction, never an order signal.
        cost_bp: optional cost per side in basis points (0-200) for expected_pct_after_costs (echoed as
        cost_bp_per_side); without it Sestante counts 10 bp per side, high for large US stocks
        (Sestante measured about 1 bp per side plus slippage on the Nasdaq-100, test T0-k).
        PROVIDER_UNAVAILABLE when Sestante is not configured or does not answer."""
        params = {"symbol": symbol, "side": side, "stop": stop, "target": target, "entry": entry,
                  "timeframe": timeframe, "horizon": horizon, "cost_bp": cost_bp}
        return await run_tool("get_bracket_odds", params,
                              lambda ctx: _get_bracket_odds(ctx, symbol, side, stop, target, entry, timeframe, horizon,
                                                            cost_bp))
