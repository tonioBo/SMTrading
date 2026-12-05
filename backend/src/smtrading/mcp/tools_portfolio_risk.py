"""get_portfolio_risk: how much a whole portfolio can lose in a day, and which positions carry the risk, from Sestante.

SMTrading sends the portfolio's open positions (signed market value in EUR, negative = short) and its equity; Sestante
takes the daily bars from its own archive and answers with the loss exceeded on 1 trading day in 20 (VaR 95 %) and the
average loss beyond it (ES 95 %), each position's share of the risk, the most correlated pairs, gross and net exposure
and the effective number of positions. Positions Sestante has no long enough history for are left out and listed
(`excluded`, with their weight).

Sestante's method (05/12/2026): each symbol's next-day variance from its HAR with the overnight gap, EWMA correlations of
the standardised returns, and an adaptive conformal threshold (ACI) instead of the normal tail. In Sestante's test T0-g
on 300 random portfolios the breaches were 5.42 % against the 5 % promised (Kupiec rejections 3.3 %); in the loss score
it is not shown better than the standard RiskMetrics (t −1.4). A market-factor version is in a shadow test until the
end of February 2027. A risk measure for sizing and limits, never an order signal.

Same contract as the other Sestante tools: address unset or tools switched off (`neurograph.indirizzo`), Sestante
unreachable, a refusal or an answer of another shape all answer PROVIDER_UNAVAILABLE.
"""

from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult

from smtrading.mcp.neurograph_http import post_neurograph, unexpected_shape
from smtrading.mcp.runtime import ToolCtx, run_tool
from smtrading.mcp.tools_forecast import neurograph_base, neurograph_caller
from smtrading.mcp.tools_portfolio import _readable_portfolio, _valuation

NOTE = ("Loss the portfolio exceeds on about 1 trading day in 20 with today's weights (var95), and the average loss on "
        "those days (es95). risk_share_pct says which positions carry the risk (weight, volatility and correlation "
        "together): a small position can carry a big share. Calibrated in Sestante's test (5.4 % breaches against 5 %), "
        "not shown better than the standard RiskMetrics. Returns in each symbol's own currency: currency moves against EUR are not included. A risk measure for sizing and limits, never an order signal.")


def _f(v: Any) -> float | None:
    return None if v is None else float(v)


def risk_answer(portfolio_id: str, equity_eur: float, out: dict) -> dict:
    """Sestante's answer (Italian keys) as the tool's result (English keys)."""
    return {
        "portfolio_id": portfolio_id, "equity_eur": round(equity_eur, 2),
        "var95_pct": float(out["var95_pct"]), "es95_pct": float(out["es95_pct"]),
        "var95_eur": _f(out.get("var95")), "es95_eur": _f(out.get("es95")),
        "sigma_pct": float(out["sigma_pct"]),
        "positions": [{"symbol": p["simbolo"], "weight_pct": float(p["peso_pct"]),
                       "daily_vol_pct": float(p["volatilita_giorno_pct"]),
                       "risk_share_pct": float(p["contributo_rischio_pct"])} for p in out["posizioni"]],
        "correlated_pairs": [{"a": c["a"], "b": c["b"], "correlation": float(c["correlazione"])}
                             for c in out.get("coppie_legate") or []],
        "gross_exposure_pct": float(out["esposizione_lorda_pct"]),
        "net_exposure_pct": float(out["esposizione_netta_pct"]),
        "effective_positions": float(out["posizioni_effettive"]),
        "historical_var95_pct": _f(out.get("storica_var95_pct")),
        "breaches_last_250_pct": _f(out.get("sforamenti_ultimi_250")),
        "excluded": [{"symbol": e["simbolo"], "weight_pct": float(e["peso_pct"]), "why": str(e.get("motivo") or "")}
                     for e in out.get("esclusi") or []],
        "as_of": str(out["al"]), "note_it": str(out.get("nota") or ""), "note": NOTE,
    }


async def _get_portfolio_risk(ctx: ToolCtx, portfolio_id: Any) -> dict:
    portfolio = await _readable_portfolio(ctx, portfolio_id)
    await neurograph_base(ctx.session)
    valuation = await _valuation(ctx, portfolio)
    positions = [{"simbolo": p.symbol, "valore": float(p.market_value_eur)}
                 for p in valuation.positions if p.market_value_eur != 0]
    equity = float(valuation.equity_eur)
    if not positions:
        return {"portfolio_id": str(portfolio.id), "equity_eur": round(equity, 2), "positions": [],
                "var95_pct": 0.0, "es95_pct": 0.0, "note": "No open positions: nothing at risk."}
    payload = {"chiamante": await neurograph_caller(ctx.session), "posizioni": positions,
               "escludi_mancanti": True}
    if equity > 0:
        payload["valore_totale"] = equity
    out = await post_neurograph(ctx.session, "portafoglio", payload)
    try:
        return risk_answer(str(portfolio.id), equity, out)
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise unexpected_shape(exc) from exc


def register(mcp: MCPServer) -> None:
    @mcp.tool(structured_output=False)
    async def get_portfolio_risk(portfolio_id: str) -> CallToolResult:
        """How much the whole portfolio can lose in one trading day, from Sestante, with today's positions. Result:
        {portfolio_id, equity_eur, var95_pct, es95_pct, var95_eur, es95_eur, sigma_pct, positions: [{symbol,
        weight_pct, daily_vol_pct, risk_share_pct}], correlated_pairs: [{a, b, correlation}], gross_exposure_pct,
        net_exposure_pct, effective_positions, historical_var95_pct, breaches_last_250_pct, excluded: [{symbol,
        weight_pct, why}], as_of, note_it, note}. var95: the loss exceeded on about 1 day in 20; es95: the average
        loss on those days; risk_share_pct: each position's share of the risk (sums to 100). Daily bars up to the last
        close; positions without enough history are left out and listed in `excluded`. Calibrated in Sestante's test
        (5.4 % breaches), not shown better than standard RiskMetrics. Needs read on the portfolio. A risk measure,
        never an order signal. PROVIDER_UNAVAILABLE when Sestante is not configured or does not answer."""
        return await run_tool("get_portfolio_risk", {"portfolio_id": portfolio_id},
                              lambda ctx: _get_portfolio_risk(ctx, portfolio_id))
