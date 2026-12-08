"""get_forecast: the risk range of a symbol from Sestante's «serie» compartment.

The bars come from SMTrading's own router (the same as get_bars); Sestante only sees the
closes and answers with the GARCH(1,1)-t range (the model that won Sestante's T0 test on
209 symbols: the time-series foundation models lost to it). It is a risk measure, not a
direction: the range is symmetric and no order ever follows from it.

SMTrading sends the symbol, its asset class, the timeframe and the OHLC bars; Sestante picks the model: on daily
bars HAR plus the scheduled events in the horizon (earnings, Fed, ECB, US CPI, US jobs report) for equities and forex,
GARCH for crypto and for other timeframes. Sestante's test (T0-f, US equities): in the windows that contain an
earnings release, GARCH's 80 % range held the next-day price 29 % of the time, HAR + events 75 %. The tool's
description and schema are unchanged (frozen catalog); the answer lists the events in `events`.

Sestante's address («Indirizzo di Sestante» in the portal's «Sestante» page, else `SMT_NEUROGRAPH_URL`, e.g.
http://192.168.4.4:18088/api/serie over the WireGuard VPN; `neurograph.indirizzo.risolvi`) must be set and the
tools switched on; otherwise, or unreachable, the answer is PROVIDER_UNAVAILABLE. The call goes from SMTrading to
Sestante, so SMTrading's own MCP stays closed to the network.
"""

from typing import Any

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.agents.models import Agent
from smtrading.common.config import get_settings
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.instruments.models import Instrument
from smtrading.instruments.service import canonical_symbol
from smtrading.marketdata.indicators_service import fetch_bars
from smtrading.marketdata.types import Bar, Timeframe
from smtrading.mcp.auth import current_agent
from smtrading.mcp.instruments import ensure_instrument
from smtrading.mcp.runtime import ToolCtx, run_tool
from smtrading.mcp.tools_market import _int, _router, _str, _timeframe
from smtrading.neurograph.indirizzo import Indirizzi, risolvi

MAX_HORIZON = 20
N_BARS = 600  # GARCH is fitted on the last closes (Sestante uses at most 2000)
MIN_BARS = 101


_EVENT_NAMES = {"utili": "earnings", "fed": "fed", "bce": "ecb", "inflazione": "us_cpi", "lavoro": "us_jobs"}


def _events(out: dict) -> list[dict]:
    return [{"type": _EVENT_NAMES.get(e["tipo"], e["tipo"]), "date": e["data"], "in_bars": int(e["fra_barre"])}
            for e in out.get("eventi") or []]


def _measured(m: dict | None) -> dict | None:
    """Sestante's live coverage of the 80 % range (its nightly check, last 30 days, same asset class and horizon), or
    None when Sestante has no measure for this class/horizon (it measures 1 and 5 daily bars)."""
    if not m:
        return None
    return {"coverage_pct": float(m["copertura_pct"]), "forecasts": int(m["previsioni"]),
            "days_checked": int(m["giorni_verificati"]), "up_to": str(m["fino_al"]), "horizon": int(m["orizzonte"])}


def _pct(x: float) -> str:
    return f"{100 * x:.2f}"


async def neurograph_base(session: AsyncSession) -> Indirizzi:
    """The connection to Sestante's «serie» compartment (`neurograph.indirizzo.risolvi`): PROVIDER_UNAVAILABLE when
    it is not configured or switched off in the «Sestante» page."""
    ng = await risolvi(session)
    if not ng.serie:
        raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE,
                       "Sestante is not configured or its tools are switched off (Sestante page, SMT_NEUROGRAPH_URL)")
    return ng


async def neurograph_caller(session: AsyncSession) -> dict:
    """Who is calling, for Sestante's call log: the agent's name (never its id or token), or the portal's page
    when there is no agent in the request."""
    agent_id = current_agent.get()
    if agent_id is None:
        # the name Luca's call log knows the page by: kept from before the «Sestante» rename
        return {"tipo": "pagina", "nome": "Pagina Neurograph"}
    agent = await session.get(Agent, agent_id)
    return {"tipo": "agente", "nome": agent.name if agent else ""}


def sestante_headers() -> dict[str, str]:
    """The key SMTrading presents to Sestante's tools (`SMT_SESTANTE_KEY`), when configured (05/12)."""
    key = get_settings().sestante_key
    return {"Authorization": f"Bearer {key.get_secret_value()}"} if key else {}


def sestante_unavailable(exc: Exception) -> SMTError:
    """PROVIDER_UNAVAILABLE for a call Sestante did not answer; a refusal (4xx/5xx) keeps its HTTP status in the
    details (`http_status`: the lab's nightly snapshot stores it with the error row)."""
    details = ({"http_status": exc.response.status_code} if isinstance(exc, httpx.HTTPStatusError) else None)
    return SMTError(ErrorCode.PROVIDER_UNAVAILABLE, f"Sestante did not answer: {type(exc).__name__}", details)


def keep_versione(meta: dict | None, out: Any) -> None:
    """Sestante's «versione» of an answer ({strumento, codice, allenato_fino}, every answer since 08/12) into `meta`,
    when the caller asked for it (the lab's nightly snapshot); the tools' answers to agents stay as they are."""
    if meta is not None:
        meta["versione"] = out.get("versione") if isinstance(out, dict) else None


def check_bars(sym: str, bars: list[Bar], what: str) -> None:
    if len(bars) < MIN_BARS:
        raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE,
                       f"not enough bars for {what} ({len(bars)} < {MIN_BARS})",
                       {"symbol": sym, "bars": len(bars)})


async def _get_forecast(ctx: ToolCtx, symbol: Any, timeframe: Any, horizon: Any) -> dict:
    sym = _str(symbol, "symbol")
    tf = _timeframe(timeframe)
    h = _int(horizon, "horizon", 5, MAX_HORIZON)
    await neurograph_base(ctx.session)
    await ensure_instrument(ctx, sym)
    bars = await fetch_bars(_router(ctx), sym, tf, N_BARS)
    return await forecast_from_bars(ctx.session, sym, tf, h, bars)


async def forecast_from_bars(session: AsyncSession, sym: str, tf: Timeframe, h: int, bars: list[Bar], *,
                             caller: dict | None = None, meta: dict | None = None) -> dict:
    """The answer of get_forecast from bars already fetched (the tool, the portal's «Sestante» page and the lab's
    nightly snapshot, which names itself as `caller` and gets Sestante's «versione» in `meta`)."""
    ng = await neurograph_base(session)
    check_bars(sym, bars, "a forecast")
    instr = await session.get(Instrument, canonical_symbol(sym))
    payload = {"chiamante": caller or await neurograph_caller(session),
               "simbolo": sym, "classe": instr.asset_class.value if instr else "", "timeframe": tf.value, "h": h,
               "barre": [{"t": b.ts.isoformat(), "o": float(b.open), "h": float(b.high), "l": float(b.low),
                          "c": float(b.close)} for b in bars]}
    try:
        async with httpx.AsyncClient(timeout=ng.timeout_strumenti) as client:
            r = await client.post(f"{ng.serie.rstrip('/')}/rischio", json=payload, headers=sestante_headers())
        r.raise_for_status()
        out = r.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise sestante_unavailable(exc) from exc
    keep_versione(meta, out)
    try:
        q = out["quantili"]
        last = float(out["ultimo"])
        steps = [
            {"step": i + 1,
             "price": {f"q{round(100 * lv)}": f"{float(p):.6g}" for lv, p in zip(q, row, strict=True)}}
            for i, row in enumerate(out["prezzi"])
        ]
        lo, hi = out["forchetta80"]
        model, bars_used, sigma = out["modello"], out["barre_usate"], float(out["sigma_h"])
        range_price = [steps[-1]["price"]["q10"], steps[-1]["price"]["q90"]]
        lo, hi = float(lo), float(hi)
        events = _events(out)
        measured = _measured(out.get("copertura_misurata"))
    except (KeyError, TypeError, ValueError, IndexError) as exc:  # an answer of an unexpected shape
        raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE,
                       f"Sestante answered in an unexpected shape: {type(exc).__name__}") from exc
    return {
        "symbol": sym, "timeframe": tf.value, "horizon": h, "model": model,
        "as_of": bars[-1].ts, "last_close": f"{last:.6g}", "bars_used": bars_used,
        "sigma_pct": _pct(sigma),
        "range80_pct": [_pct(lo), _pct(hi)],
        "range80_price": range_price,
        "steps": steps,
        "events": events,
        "measured_coverage": measured,
        "note": ("Risk range, not a direction: 8 times out of 10 the price at `horizon` bars should "
                 "fall inside range80. Use it for sizing, stops and alert levels; it never "
                 "justifies an order by itself."
                 + (f" Measured live: the range held {measured['coverage_pct']} % of the time in the last 30 days "
                    f"for this asset class and horizon (measured_coverage): size on that number, not on 80 %."
                    if measured else "")
                 + (" Scheduled events inside the horizon (see `events`) are already priced into the range: "
                    "earnings especially can move the price several times a normal day." if events else "")),
    }


def register(mcp: MCPServer) -> None:
    @mcp.tool(structured_output=False)
    async def get_forecast(symbol: str, timeframe: str = "1d", horizon: int | str | None = 5) -> CallToolResult:
        """Risk range of a symbol `horizon` bars ahead (1-20, default 5), from Sestante's
        GARCH(1,1)-t on the symbol's closed bars (timeframe 1d or 1h recommended). Result:
        {symbol, timeframe, horizon, model, as_of, last_close, sigma_pct, range80_pct: [low%,
        high%], range80_price, steps: [{step, price: {q10..q90}}], measured_coverage, note}.
        measured_coverage {coverage_pct, forecasts, days_checked, up_to, horizon} (or null): how
        often the range really held in the last 30 days; size on it, not on 80 %. A risk measure for
        sizing, stops and alert levels: symmetric, no direction, never an order signal.
        PROVIDER_UNAVAILABLE when Sestante is not configured or does not answer."""
        params = {"symbol": symbol, "timeframe": timeframe, "horizon": horizon}
        return await run_tool("get_forecast", params,
                              lambda ctx: _get_forecast(ctx, symbol, timeframe, horizon))
