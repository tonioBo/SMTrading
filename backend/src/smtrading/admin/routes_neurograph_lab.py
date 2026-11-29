"""Admin API of the «Neurograph» page: the agents' Neurograph tools tried by hand, admin only, never MCP.

    GET  /api/neurograph-lab/{symbol}?timeframe=1d|1h&horizon=1..20
            {symbol, name, asset_class, timeframe, horizon, bars: [{ts, open, high, low, close, volume}],
             forecast: the answer of get_forecast | null, regime: the answer of get_regime | null,
             error: {code, message} | null}
            the bars are the same the tool sends (the last 600 closed bars); a Neurograph failure keeps the bars
            and answers the error beside them
    POST /api/neurograph-lab/{symbol}/bracket  {side: buy|sell, stop, target, entry?, timeframe?, horizon?}
            the answer of get_bracket_odds (400 INVALID_ORDER for a bracket on the wrong side of the entry,
            PROVIDER_UNAVAILABLE when Neurograph is not configured or does not answer)

Only instruments already in the catalog (404 otherwise): the page discovers nothing. The calls reach Neurograph
exactly as the agents' calls do (SMTrading calls Neurograph, never the reverse); the answers are risk measures and
the page places no order.
"""

from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from smtrading.admin.auth import DbSession, require_admin
from smtrading.admin.routes_explore import _bar_dto, _instrument
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.marketdata.indicators_service import fetch_bars
from smtrading.marketdata.types import Timeframe
from smtrading.mcp.tools_bracket import _price, bracket_from_bars
from smtrading.mcp.tools_forecast import MAX_HORIZON, N_BARS, forecast_from_bars
from smtrading.mcp.tools_regime import regime_from_bars

router = APIRouter(prefix="/api/neurograph-lab", tags=["neurograph"], dependencies=[Depends(require_admin)])


def _router(request: Request):
    r = request.app.state.mcp_runtime.router
    if r is None:
        raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE, "dati di mercato non disponibili")
    return r


@router.get("/{symbol}")
async def lab(request: Request, symbol: str, session: DbSession,
              timeframe: Literal["1d", "1h"] = "1d",
              horizon: int = Query(5, ge=1, le=MAX_HORIZON)) -> dict:
    instr = await _instrument(session, symbol)
    tf = Timeframe(timeframe)
    bars = await fetch_bars(_router(request), instr.symbol, tf, N_BARS)
    forecast: dict[str, Any] | None = None
    error = None
    try:
        forecast = await forecast_from_bars(session, instr.symbol, tf, horizon, bars)
    except SMTError as exc:
        error = {"code": str(exc.code), "message": exc.message}
    regime: dict[str, Any] | None = None
    if error is None:  # Neurograph answers: the risk context too (get_regime)
        try:
            regime = await regime_from_bars(session, instr.symbol, tf, horizon, bars)
        except SMTError:
            regime = None
    return {"symbol": instr.symbol, "name": instr.name, "asset_class": instr.asset_class.value,
            "timeframe": tf.value, "horizon": horizon, "bars": [_bar_dto(b) for b in bars],
            "forecast": forecast, "regime": regime, "error": error}


class BracketIn(BaseModel):
    side: Literal["buy", "sell"]
    stop: float = Field(gt=0)
    target: float = Field(gt=0)
    entry: float | None = Field(None, gt=0)
    timeframe: Literal["1d", "1h"] = "1d"
    horizon: int = Field(10, ge=1, le=MAX_HORIZON)


@router.post("/{symbol}/bracket")
async def bracket(request: Request, symbol: str, body: BracketIn, session: DbSession) -> dict:
    instr = await _instrument(session, symbol)
    tf = Timeframe(body.timeframe)
    bars = await fetch_bars(_router(request), instr.symbol, tf, N_BARS)
    entry = _price(body.entry, "entry") if body.entry is not None else None
    return await bracket_from_bars(session, instr.symbol, tf, body.horizon, body.side == "buy",
                                   body.stop, body.target, entry, bars)
