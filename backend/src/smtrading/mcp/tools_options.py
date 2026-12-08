"""Option tools (spec opzioni §11, plan Task 12): get_option_expirations, get_option_chain,
preview_option_order, place_option_order.

Registered with every other tool, but listed and callable only while the options system
switch is on (`server.SMTradingServer`): switched off (or without a runtime, e.g. the
fingerprint computed in a test) they are absent from tools/list and a call answers exactly
like an unknown tool, so the agents' catalog and `FROZEN_FINGERPRINT` stay as they were.
No role gets them yet (`roles.NO_ROLE`, «decisione di Matteo attesa»): only an agent
without a role sees them.

Quantities are in contracts here (1 contract = 100 share-equivalents in the ledger:
`options.occ.qty_of`); a sell only closes (sell_to_close), opening is a limit buy
(buy_to_open), `day` only. The answers are in English, with `contracts`,
`premium_total` (USD), `max_loss`, `breakeven`, `dte` and `indicative` (Alpaca's free
feed: prices are indicative).
"""

import logging
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.engine import service as engine
from smtrading.engine.models import OrderSide, OrderType, TimeInForce
from smtrading.engine.service import PlaceOrderRequest
from smtrading.instruments.models import Instrument
from smtrading.mcp.dto import parse_decimal, parse_int, to_jsonable
from smtrading.mcp.runtime import ToolCtx, get_runtime, get_runtime_or_none, run_tool
from smtrading.options import chain as chains
from smtrading.options.models import OptionContract
from smtrading.options.occ import OPTION_MULTIPLIER, contracts, is_occ, qty_of
from smtrading.options.risk import days_to_expiry
from smtrading.options.switch import options_switch

log = logging.getLogger(__name__)

OPTIONS_TOOLS = ("get_option_expirations", "get_option_chain", "preview_option_order",
                 "place_option_order")
MAX_CONTRACTS = 1000
SOURCE = "agent"
HTTP_TIMEOUT_S = 15.0


def http_client() -> httpx.AsyncClient:
    """The client of Alpaca's options requests (replaced in tests)."""
    return httpx.AsyncClient(timeout=HTTP_TIMEOUT_S)


async def options_visible() -> bool:
    """True only with a runtime and the options system switch on (30 s cache)."""
    runtime = get_runtime_or_none()
    if runtime is None:
        return False
    try:
        async with runtime.sessionmaker() as session:
            return (await options_switch(session)).on
    except Exception:
        log.warning("options switch unreadable: option tools hidden", exc_info=True)
        return False


def _invalid(field: str, message: str) -> SMTError:
    return SMTError(ErrorCode.INVALID_ORDER, message, {"field": field})


def _option_symbol(symbol: Any) -> str:
    if not isinstance(symbol, str) or not symbol.strip():
        raise _invalid("symbol", "symbol is required")
    sym = symbol.strip().upper()
    if not is_occ(sym):
        raise _invalid("symbol", "symbol must be an option contract (OCC, e.g. "
                                 "AAPL270115C00200000, from get_option_chain); for stocks use "
                                 "place_order")
    return sym


def _contracts(n: Any) -> int:
    value = parse_int(n, "contracts", 1, MAX_CONTRACTS)
    if value is None:
        raise _invalid("contracts", "contracts is required")
    return value


async def _ensure_contract(ctx: ToolCtx, symbol: str) -> None:
    """The contract's instrument, created from Alpaca's contract when missing (in its own
    session, committed: it stays when the order is then refused)."""
    from smtrading.options.contracts import contracts_client, ensure_contract

    if (await ctx.session.get(OptionContract, symbol) is not None
            and await ctx.session.get(Instrument, symbol) is not None):
        return
    runtime = get_runtime()
    async with runtime.sessionmaker() as session, http_client() as http:
        await ensure_contract(session, await contracts_client(session, http), symbol)
        await session.commit()


def _request(ctx: ToolCtx, pid, symbol: str, n: int, action: Any, limit_price: Any,
             client_order_id: Any = None, decision_id: int | None = None) -> PlaceOrderRequest:
    if action not in ("buy_to_open", "sell_to_close"):
        raise _invalid("action", "action must be buy_to_open or sell_to_close")
    limit = parse_decimal(limit_price, "limit_price")
    if action == "buy_to_open" and limit is None:
        raise _invalid("limit_price", "limit_price is required to open (buy_to_open)")
    if client_order_id is not None and (not isinstance(client_order_id, str)
                                        or not client_order_id.strip()):
        raise _invalid("client_order_id", "client_order_id must be a non-empty string")
    return PlaceOrderRequest(
        portfolio_id=pid, symbol=symbol,
        side=OrderSide.buy if action == "buy_to_open" else OrderSide.sell,
        type=OrderType.limit if limit is not None else OrderType.market,
        tif=TimeInForce.day, qty=qty_of(n), limit_price=limit,
        reduce_only=action == "sell_to_close",
        client_order_id=client_order_id.strip() if client_order_id else None,
        agent_id=str(ctx.agent_id), source=SOURCE, decision_id=decision_id,
    )


async def _facts(ctx: ToolCtx, symbol: str, n: int, action: str,
                 price: Decimal | None) -> dict[str, Any]:
    from smtrading.engine.execution import _indicative_option_feed

    c = await ctx.session.get(OptionContract, symbol)
    out: dict[str, Any] = {"contracts": n, "multiplier": OPTION_MULTIPLIER,
                           "indicative": await _indicative_option_feed(ctx.session)}
    if c is not None:
        out |= {"underlying": c.underlying, "right": c.right, "strike": c.strike,
                "expiry": c.expiry.isoformat(), "dte": days_to_expiry(c.expiry, datetime.now(UTC))}
    if price is not None:
        premium = price * OPTION_MULTIPLIER * n
        out["premium_total"] = premium
        out["premium_currency"] = "USD"
        if action == "buy_to_open":
            out["max_loss"] = premium  # plus the fees (estimated_fee)
            if c is not None:
                out["breakeven"] = c.strike + price if c.right == "call" else c.strike - price
    return to_jsonable(out)


def register(mcp: MCPServer) -> None:
    @mcp.tool(structured_output=False)
    async def get_option_expirations(underlying: str) -> CallToolResult:
        """The option expiries of a US stock or ETF (the next 180 days): {underlying,
        expirations: [{date, dte}]}, nearest first. Read once a day per underlying, then
        cached. Options exist only for us_equity instruments."""
        params = {"underlying": underlying}

        async def fn(ctx: ToolCtx) -> Any:
            if not isinstance(underlying, str) or not underlying.strip():
                raise _invalid("underlying", "underlying is required")
            async with http_client() as http:
                rows = await chains.expirations(
                    chains.ChainCtx(ctx.session, ctx.redis, http, ctx.qs), underlying)
            return {"underlying": underlying.strip().upper(), "expirations": rows}

        return await run_tool("get_option_expirations", params, fn)

    @mcp.tool(structured_output=False)
    async def get_option_chain(underlying: str, expiry: str,
                               right: Literal["call", "put"] | None = None,
                               strikes_around: int = 10) -> CallToolResult:
        """The option chain of one expiry (YYYY-MM-DD, from get_option_expirations):
        {underlying, expiry, dte, spot, feed, indicative, rows: [{strike, call, put}]}; each
        side {symbol (OCC, to use in preview_option_order/place_option_order), bid, ask,
        mid, spread_pct, last, iv, delta, gamma, theta, vega, rho, greeks_source ("alpaca"
        or "calcolate": computed, display only), open_interest, itm, standard, tradable,
        indicative}. right: call or put (both when omitted); strikes_around: strikes on
        each side of the price (default 10, at most 50). Prices are per share: one
        contract is 100 shares. indicative true: Alpaca's free feed, prices indicative."""
        params = {"underlying": underlying, "expiry": expiry, "right": right,
                  "strikes_around": strikes_around}

        async def fn(ctx: ToolCtx) -> Any:
            if not isinstance(underlying, str) or not underlying.strip():
                raise _invalid("underlying", "underlying is required")
            n = parse_int(strikes_around, "strikes_around", 1, chains.MAX_STRIKES_AROUND)
            async with http_client() as http:
                return await chains.chain(
                    chains.ChainCtx(ctx.session, ctx.redis, http, ctx.qs), underlying, expiry,
                    right, n or 10)

        return await run_tool("get_option_chain", params, fn)

    @mcp.tool(structured_output=False)
    async def preview_option_order(
        portfolio_id: str, symbol: str, contracts: int,
        action: Literal["buy_to_open", "sell_to_close"], limit_price: str | None = None,
    ) -> CallToolResult:
        """Run the pre-trade checks of an option order without placing it: {ok, code,
        message, estimated_price, estimated_notional_eur, estimated_fee, buying_power_after_eur,
        contracts, multiplier, underlying, right, strike, expiry, dte, premium_total,
        premium_currency, max_loss, breakeven, indicative}. symbol: the OCC symbol from
        get_option_chain; contracts: whole contracts (1 = 100 shares); action:
        buy_to_open (limit_price per share required) or sell_to_close (without
        limit_price: a limit at the current bid). premium_total = price × 100 ×
        contracts in USD; max_loss of a buy is the premium plus fees. Paid from cash only,
        never with leverage. A refused check is ok=false with its code (OPTION_RULE with
        details.rule for an options limit). Needs read."""
        params = {"portfolio_id": portfolio_id, "symbol": symbol, "contracts": contracts,
                  "action": action, "limit_price": limit_price}

        async def fn(ctx: ToolCtx) -> Any:
            from smtrading.mcp.tools_orders import _portfolio

            pid = await _portfolio(ctx, portfolio_id, "read")
            sym, n = _option_symbol(symbol), _contracts(contracts)
            req = _request(ctx, pid, sym, n, action, limit_price)
            await _ensure_contract(ctx, sym)
            result = to_jsonable(await engine.preview_order(ctx.session, ctx.qs, req,
                                                            redis=ctx.redis))
            price = req.limit_price or parse_decimal(result.get("estimated_price"), "price")
            return {**result, **await _facts(ctx, sym, n, action, price)}

        return await run_tool("preview_option_order", params, fn)

    @mcp.tool(structured_output=False)
    async def place_option_order(
        portfolio_id: str, symbol: str, contracts: int,
        action: Literal["buy_to_open", "sell_to_close"], limit_price: str | None = None,
        decision_id: int | None = None, client_order_id: str | None = None,
    ) -> CallToolResult:
        """Place an option order (day only, it expires at the close); returns the order with
        `contracts` (its qty is in shares: contracts × 100) and the facts of
        preview_option_order. symbol: the OCC symbol from get_option_chain; action:
        buy_to_open (a limit, limit_price per share required) or sell_to_close (closes
        held contracts only; without limit_price a limit at the current bid). Selling
        options you do not hold is refused. A refused order is stored as rejected and
        returned as an error with its code (OPTION_RULE, details.rule, for an options
        limit). get_positions shows held options with contracts, expiry, strike, right
        and dte; open positions are closed automatically the trading day before expiry.
        decision_id (optional): your decision behind it (log_decision);
        client_order_id (optional): re-sending it returns the same order. Needs trade."""
        params = {"portfolio_id": portfolio_id, "symbol": symbol, "contracts": contracts,
                  "action": action, "limit_price": limit_price, "decision_id": decision_id,
                  "client_order_id": client_order_id}

        async def fn(ctx: ToolCtx) -> Any:
            from smtrading.mcp.dto import order_dto
            from smtrading.mcp.tools_orders import _decision, _loaded, _portfolio

            pid = await _portfolio(ctx, portfolio_id, "trade")
            sym, n = _option_symbol(symbol), _contracts(contracts)
            req = _request(ctx, pid, sym, n, action, limit_price, client_order_id,
                           await _decision(ctx, decision_id))
            await _ensure_contract(ctx, sym)
            order = await _loaded(ctx, await engine.place_order(ctx.session, ctx.qs, req,
                                                                redis=ctx.redis))
            dto = to_jsonable(order_dto(order)) | {"contracts": contracts_of(order.qty)}
            return {**dto, **await _facts(ctx, sym, n, action, order.limit_price)}

        return await run_tool("place_option_order", params, fn, commit_on_error=True)


def contracts_of(qty: Decimal | None) -> int | None:
    return None if qty is None else contracts(qty)
