"""get_target_cost_check: a target and a stop against a broker's round-trip cost (commissions and spread), read only.

The commission per side comes from SMTrading's broker fee presets (`fees.broker_presets`: the figures the portal proposes
for a portfolio linked to that broker, e.g. Alpaca US equities 0, Alpaca crypto 0.25 % taker, eToro crypto 1 %); the
spread from the router's quote when it has bid and ask, else a documented default (`autorules.cost_check`). Information
for the agent's own evaluation: it never blocks or changes a rule or an order. A portfolio's own fee rules can differ from
the preset; the automatic rules' cost guard uses those (commissions only).
"""

from decimal import Decimal
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult

from smtrading.autorules.cost_check import cost_check, quote_spread
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.fees.broker_presets import BROKER_KINDS, PRESETS
from smtrading.instruments.models import Instrument
from smtrading.instruments.service import canonical_symbol
from smtrading.mcp.dto import parse_decimal
from smtrading.mcp.instruments import ensure_instrument
from smtrading.mcp.runtime import ToolCtx, run_tool
from smtrading.mcp.tools_market import _str

MAX_PCT = Decimal(50)
_ALIASES = {"trading212": "t212", "trading 212": "t212"}


def _family(broker: Any) -> str:
    b = _str(broker, "broker").casefold()
    family = _ALIASES.get(b) or (b if b in PRESETS else BROKER_KINDS.get(b))
    if family is None:
        raise SMTError(ErrorCode.INVALID_ORDER, f"broker must be one of {', '.join(sorted(PRESETS))}",
                       {"field": "broker", "broker": broker})
    return family


def _pct(v: Any, field: str, *, required: bool) -> Decimal | None:
    if v is None or v == "":
        if required:
            raise SMTError(ErrorCode.INVALID_ORDER, f"{field} is required", {"field": field})
        return None
    d = parse_decimal(v, field)
    if d is None or not 0 < d <= MAX_PCT:
        raise SMTError(ErrorCode.INVALID_ORDER, f"{field} must be a distance in percent, above 0 and up to {MAX_PCT}",
                       {"field": field})
    return d.normalize()


async def _get_target_cost_check(ctx: ToolCtx, symbol: Any, broker: Any, target_pct: Any, stop_pct: Any) -> dict:
    sym = _str(symbol, "symbol")
    family = _family(broker)
    target = _pct(target_pct, "target_pct", required=True)
    stop = _pct(stop_pct, "stop_pct", required=True)
    assert target is not None and stop is not None
    await ensure_instrument(ctx, sym)
    instr = await ctx.session.get(Instrument, canonical_symbol(sym))
    if instr is None:
        raise SMTError(ErrorCode.SYMBOL_NOT_FOUND, "symbol not found", {"symbol": sym})
    preset = PRESETS[family]
    entry = next((e for e in preset.entries if e.asset_class == instr.asset_class.value),
                 next(e for e in preset.entries if e.asset_class is None))
    spread, source = await quote_spread(ctx.qs, sym, instr.asset_class)
    check = cost_check(entry.pct * 2, spread, source, target, stop)
    return {"symbol": sym, "asset_class": instr.asset_class.value, "broker": preset.broker,
            "commission_pct_per_side": str(entry.pct), "fixed_fee_per_order": str(entry.fixed),
            "fx_pct_per_side_if_converted": str(entry.fx_pct), "fee_note_it": entry.note,
            "fee_source_it": entry.source_note, **check}


def register(mcp: MCPServer) -> None:
    @mcp.tool(structured_output=False)
    async def get_target_cost_check(symbol: str, broker: str, target_pct: float | str,
                                  stop_pct: float | str) -> CallToolResult:
        """Before proposing an automatic rule (or any target/stop): the round-trip cost for `broker` (alpaca, t212,
        etoro) and the symbol's asset class, against target_pct and stop_pct (distances in percent, e.g. 0.5).
        Result: {symbol, asset_class, broker, commission_pct_per_side, fixed_fee_per_order,
        fx_pct_per_side_if_converted, fee_note_it, fee_source_it, commission_round_trip_pct, spread_pct,
        spread_source (quote|default), round_trip_cost_pct, target_pct, stop_pct, target_over_cost, stop_over_cost,
        multiple, below_3x_costs, note}. Commissions from SMTrading's broker fee presets, spread from the live quote
        when available. Slippage, regulatory and currency fees are not counted. Information only: it never blocks or
        changes a rule or an order."""
        params = {"symbol": symbol, "broker": broker, "target_pct": target_pct, "stop_pct": stop_pct}
        return await run_tool("get_target_cost_check", params,
                              lambda ctx: _get_target_cost_check(ctx, symbol, broker, target_pct, stop_pct))
