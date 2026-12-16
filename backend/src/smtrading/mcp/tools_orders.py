"""Order tools: check_tradable, preview_order, place_order, place_bracket_order, place_oco_order,
modify_order, cancel_order, cancel_all_orders, get_order, list_orders, close_position,
close_all_positions.

Mutating tools need `trade` on the portfolio, get_order/list_orders/preview_order need
`read`; an order_id tool checks the permission on the order's own portfolio (a missing
order is NOT_FOUND). Orders are placed with source="agent" and the calling agent's id.
The placing tools commit on error too, so rejected orders are stored (run_tool).
The order-creating tools take an optional `decision_id`: one of the calling agent's own
decisions (log_decision), stored in `orders.decision_id`; any other id is dropped (not linked)
(field decision_id) and nothing is stored.
preview_order, place_order and place_bracket_order take `day_trade` (default false): a buy
meant to be closed in the same session, accepted only on a portfolio with
`intraday_enabled`; anywhere else, or on a sell, INVALID_ORDER (field day_trade) and
nothing is stored. The engine then applies the day checks (day leverage, broker
buying power; no cap on the number of day trades). 01/12: on a portfolio with `intraday_enabled` the engine treats every buy of
a stock or ETF as a day trade, false included (the tool descriptions are unchanged).
"""

import asyncio
import logging
from typing import Any, Literal
from uuid import UUID

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult
from sqlalchemy import select

from smtrading.activity.models import Decision
from smtrading.agents.service import agent_portfolio_ids, require_permission
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.engine import service as engine
from smtrading.engine.models import (
    OPEN_STATUSES,
    Fill,
    Order,
    OrderSide,
    OrderStatus,
    OrderType,
    TimeInForce,
)
from smtrading.engine.service import PlaceOrderRequest
from smtrading.mcp.dto import (
    fill_dto,
    order_dto,
    parse_decimal,
    parse_enum,
    parse_int,
    parse_uuid,
    to_jsonable,
)
from smtrading.mcp.instruments import DISCOVER_CAP_S, discover_many, ensure_instrument
from smtrading.mcp.runtime import ToolCtx, get_runtime, run_tool
from smtrading.portfolios.models import Portfolio

MAX_ORDERS = 500
SOURCE = "agent"
_OCO_LEG_KEYS = frozenset({"type", "limit_price", "stop_price"})

Num = str | float | None

log = logging.getLogger(__name__)


def _invalid(field: str, message: str) -> SMTError:
    return SMTError(ErrorCode.INVALID_ORDER, message, {"field": field})


def _required[T](value: T | None, field: str) -> T:
    if value is None:
        raise _invalid(field, f"{field} is required")
    return value


def _str(v: Any, field: str, *, required: bool = False) -> str | None:
    if v is None:
        return _required(None, field) if required else None
    if not isinstance(v, str) or not v.strip():
        raise _invalid(field, f"{field} must be a non-empty string")
    return v.strip()


async def _portfolio(ctx: ToolCtx, portfolio_id: Any, needed: Literal["read", "trade"]) -> UUID:
    pid = _required(parse_uuid(portfolio_id, "portfolio_id"), "portfolio_id")
    await require_permission(ctx.session, ctx.agent_id, pid, needed)
    return pid


async def _order(ctx: ToolCtx, order_id: Any, needed: Literal["read", "trade"]) -> Order:
    oid = _required(parse_uuid(order_id, "order_id"), "order_id")
    order = await engine.get_order(ctx.session, oid)
    await require_permission(ctx.session, ctx.agent_id, order.portfolio_id, needed)
    return order


async def _decision(ctx: ToolCtx, decision_id: Any) -> int | None:
    """None, or the id of one of the calling agent's own decisions. An unknown id or another
    agent's decision is dropped (the order goes on without the link, logged): on 04/12 every
    Execution Supervisor entry and close was first refused for the Risk Manager's approval id
    and placed again 8-10 s later. A malformed id stays INVALID_ORDER."""
    did = parse_int(decision_id, "decision_id", 1, 2**63 - 1)
    if did is None:
        return None
    owner = await ctx.session.scalar(select(Decision.agent_id).where(Decision.id == did))
    if owner is None or owner != ctx.agent_id:
        log.info("decision_id %s is not one of the caller's own decisions: not linked", did)
        return None
    return did


OPTION_TOOL = ("option contracts are ordered with place_option_order (contracts, action "
               "buy_to_open or sell_to_close) and checked with preview_option_order; "
               "close_position closes a held option")


async def _not_an_option(ctx: ToolCtx, symbol: Any) -> None:
    """With options on, an OCC symbol is for the option tools (INVALID_ORDER, field symbol);
    with them off it goes on: the engine refuses an open («opzioni non attive») and lets a
    sell that only closes through (spec opzioni §1)."""
    from smtrading.options.occ import is_occ
    from smtrading.options.switch import options_switch

    if (isinstance(symbol, str) and is_occ(symbol.strip().upper())
            and (await options_switch(ctx.session)).on):
        raise _invalid("symbol", OPTION_TOOL)


DAY_TRADE_OFF = ("day_trade is accepted only on a portfolio in day mode (get_risk_limits "
                 "shows day_trading); place the order without it")
DAY_TRADE_SELL = "day_trade marks a buy entry only; send sells without it"


async def _day_trade(ctx: ToolCtx, pid: UUID, day_trade: Any, side: Any) -> bool:
    """False, or True for a buy on a portfolio with `intraday_enabled` (INVALID_ORDER, field
    day_trade, otherwise; nothing stored)."""
    if day_trade is None or day_trade is False:
        return False
    if day_trade is not True:
        raise _invalid("day_trade", "day_trade must be true or false")
    portfolio = await ctx.session.get(Portfolio, pid)
    if portfolio is None or not portfolio.intraday_enabled:
        raise _invalid("day_trade", DAY_TRADE_OFF)
    parsed = parse_enum(OrderSide, side, "side")
    if parsed is not None and parsed != OrderSide.buy:  # no side: _request refuses it
        raise _invalid("day_trade", DAY_TRADE_SELL)
    return True


def _request(
    ctx: ToolCtx, pid: UUID, symbol: Any, side: Any, type: Any, *, qty: Num = None,
    notional: Num = None, limit_price: Num = None, stop_price: Num = None,
    trail_pct: Num = None, trail_amount: Num = None, tif: Any = "gtc",
    client_order_id: Any = None, valid_until: Any = None, decision_id: int | None = None,
    day_trade: bool = False,
) -> PlaceOrderRequest:
    return PlaceOrderRequest(
        portfolio_id=pid,
        symbol=_str(symbol, "symbol", required=True),  # type: ignore[arg-type]
        side=_required(parse_enum(OrderSide, side, "side"), "side"),
        type=_required(parse_enum(OrderType, type, "type"), "type"),
        tif=_required(parse_enum(TimeInForce, tif, "tif"), "tif"),
        qty=parse_decimal(qty, "qty"),
        notional=parse_decimal(notional, "notional"),
        limit_price=parse_decimal(limit_price, "limit_price"),
        stop_price=parse_decimal(stop_price, "stop_price"),
        trail_pct=parse_decimal(trail_pct, "trail_pct"),
        trail_amount=parse_decimal(trail_amount, "trail_amount"),
        client_order_id=_str(client_order_id, "client_order_id"),
        agent_id=str(ctx.agent_id),
        source=SOURCE,
        valid_until=valid_until,  # checked by the engine (INVALID_ORDER, field valid_until)
        decision_id=decision_id,  # checked by _decision
        day_trade=day_trade,  # checked by _day_trade
    )


def _oco_leg(
    ctx: ToolCtx, pid: UUID, field: str, leg: Any, symbol: Any, side: Any, qty: Num, tif: Any,
    decision_id: int | None,
) -> PlaceOrderRequest:
    if not isinstance(leg, dict):
        raise _invalid(field, f"{field} must be an object {{type, limit_price?, stop_price?}}")
    unknown = set(leg) - _OCO_LEG_KEYS
    if unknown:
        raise _invalid(field, f"{field} has unknown keys: {sorted(unknown)}")
    return _request(
        ctx, pid, symbol, side, leg.get("type"), qty=_required(qty, "qty"),
        limit_price=leg.get("limit_price"), stop_price=leg.get("stop_price"), tif=tif,
        decision_id=decision_id,
    )


OPEN_ALIAS = "open"


def _parse_statuses(v: str | list[str] | None) -> list[OrderStatus] | None:
    """Order statuses (case-insensitive); "open" stands for every status not final yet
    (new, held, queued, pending, triggered, partially_filled)."""
    if v is None:
        return None
    values = [v] if isinstance(v, str) else v
    if not isinstance(values, list) or not values:
        raise _invalid("status", "status must be an order status or a non-empty list of them")
    out: list[OrderStatus] = []
    for s in values:
        if isinstance(s, str) and s.strip().lower() == OPEN_ALIAS:
            out += sorted(OPEN_STATUSES)
            continue
        try:
            out.append(parse_enum(OrderStatus, s, "status"))  # type: ignore[arg-type]
        except SMTError:
            allowed = [m.value for m in OrderStatus]
            raise SMTError(ErrorCode.INVALID_ORDER,
                           f"status {s!r} is not an order status: use one of {allowed}, or "
                           f'"{OPEN_ALIAS}" for every order not final yet',
                           {"field": "status", "allowed": [*allowed, OPEN_ALIAS]}) from None
    return list(dict.fromkeys(out))


async def _loaded[T: Order | list[Order]](ctx: ToolCtx, result: T) -> T:
    """Reload the orders so server-side values (created_at, onupdate updated_at) expired
    by a flush are present: the result is serialised without lazy IO."""
    for order in result if isinstance(result, list) else [result]:
        await ctx.session.refresh(order)
    return result


async def _fills(ctx: ToolCtx, order_id: UUID) -> list[dict]:
    rows = await ctx.session.scalars(
        select(Fill).where(Fill.order_id == order_id).order_by(Fill.created_at, Fill.id)
    )
    return [fill_dto(f) for f in rows]


async def _tradable(ctx: ToolCtx, pid: UUID, symbols: list[str]) -> dict[str, dict]:
    """Plan 44: symbol -> {tradable, long_unleveraged, short, fractional, partial_close,
    reason, min_order_usd} on the portfolio (cached, else asked to its broker now)."""
    from smtrading.brokers.tradability import portfolio_tradability

    answers = await portfolio_tradability(
        ctx.session, get_runtime().sessionmaker, ctx.redis, pid, symbols)
    return {s: t.dto() for s, t in answers.items()}


# check_tradable within Paperclip's ~10 s (revisione velocità 15/12/2026): the unknown symbols
# discovered for at most DISCOVER_CAP_S (mcp.instruments), the broker asked until CHECK_CAP_S from the start of the
# call; what is not answered by then is «tradable: null» (retry later) and goes on in the
# background, so the next call finds it in the catalog and in the cache
CHECK_CAP_S = 7.5
_checking: set[asyncio.Task] = set()  # broker checks past the cap, finishing in the background


async def _tradable_within(ctx: ToolCtx, pid: UUID, symbols: list[str], cap_s: float
                           ) -> dict[str, dict]:
    """`_tradable` for at most `cap_s` seconds: past it, the cached answers and unknown for the
    others, while the broker's check goes on in the background (its own session)."""
    from smtrading.brokers.tradability import portfolio_tradability

    runtime = get_runtime()

    async def full():
        async with runtime.sessionmaker() as session:
            return await portfolio_tradability(
                session, runtime.sessionmaker, ctx.redis, pid, symbols)

    task = asyncio.create_task(full())
    done, _ = await asyncio.wait({task}, timeout=max(0.0, cap_s))
    if done:
        answers = task.result()
    else:
        _checking.add(task)
        task.add_done_callback(_checked)
        answers = await portfolio_tradability(
            ctx.session, runtime.sessionmaker, ctx.redis, pid, symbols, network=False)
    return {s: t.dto() for s, t in answers.items()}


def _checked(task: asyncio.Task) -> None:
    _checking.discard(task)
    if not task.cancelled() and task.exception() is not None:
        log.warning("check_tradable in the background failed: %s",
                    type(task.exception()).__name__)


async def _check_tradable(ctx: ToolCtx, portfolio_id: Any, symbols: Any) -> dict[str, dict]:
    from smtrading.brokers.tradable import unknown

    loop = asyncio.get_running_loop()
    deadline = loop.time() + CHECK_CAP_S
    pid = await _portfolio(ctx, portfolio_id, "read")
    syms = _symbols(symbols)
    # discover what the catalog lacks; a refusal is «not found», a discovery still running is unknown
    _, pending = await discover_many(ctx, syms, cap_s=DISCOVER_CAP_S)
    answers = await _tradable_within(ctx, pid, syms, deadline - loop.time())
    for sym in pending:
        if sym in answers:
            answers[sym] = unknown().dto()
    return answers


def _symbols(v: Any) -> list[str]:
    values = [v] if isinstance(v, str) else v
    if (not isinstance(values, list) or not values
            or not all(isinstance(x, str) and x.strip() for x in values)):
        raise _invalid("symbols", "symbols must be a non-empty list of symbols")
    return [x.strip() for x in values]  # no cap on their number (03/12/2026)


async def _list_orders(ctx: ToolCtx, portfolio_id: Any, status: Any, limit: Any) -> list[Order]:
    """list_orders' body (also get_snapshot's «ordini_aperti»)."""
    statuses = _parse_statuses(status)
    n = parse_int(limit, "limit", 1, MAX_ORDERS) or 100
    if portfolio_id is not None:
        pid = await _portfolio(ctx, portfolio_id, "read")
        return await engine.list_orders(ctx.session, pid, status=statuses, limit=n)
    rows: list[Order] = []
    for pid in await agent_portfolio_ids(ctx.session, ctx.agent_id):
        rows += await engine.list_orders(ctx.session, pid, status=statuses, limit=n)
    rows.sort(key=lambda o: (o.created_at, str(o.id)), reverse=True)
    return rows[:n]


def register(mcp: MCPServer) -> None:
    @mcp.tool(structured_output=False)
    async def check_tradable(portfolio_id: str, symbols: list[str] | str) -> CallToolResult:
        """Which instruments can really be bought in this portfolio, as its broker
        allows: {symbol: {tradable, long_unleveraged, short, fractional, partial_close,
        reason, min_order_usd}}. tradable true: a position can be opened; false: it cannot (reason, in
        Italian, says why: e.g. «non disponibile presso il broker», «solo con leva presso
        il broker», «strumento non
        trovato»); null: not known now (retry later). long_unleveraged: a buy without
        leverage is accepted; short: a short sale can be opened; fractional: fractional
        quantities (an EU share or ETF, lot_size 1 in the catalog, then takes quantities
        in hundredths, e.g. 2.43, on this portfolio); partial_close: part of a position
        can be sold; min_order_usd: the broker's smallest position in USD (a buy in
        fractions must be worth at least it plus 5 %, 20 USD when null). A buy of an instrument
        with tradable false is refused (INVALID_ORDER). At most 50 symbols. Needs read."""
        params = {"portfolio_id": portfolio_id, "symbols": symbols}

        return await run_tool("check_tradable", params,
                              lambda ctx: _check_tradable(ctx, portfolio_id, symbols))

    @mcp.tool(structured_output=False)
    async def preview_order(
        portfolio_id: str, symbol: str, side: str, type: str, qty: Num = None,
        notional: Num = None, limit_price: Num = None, stop_price: Num = None,
        trail_pct: Num = None, trail_amount: Num = None, day_trade: bool = False,
    ) -> CallToolResult:
        """Run the pre-trade checks without placing anything: {ok, code, message,
        estimated_price, estimated_notional_eur, estimated_fee, estimated_fx_fee_eur,
        buying_power_after_eur, tradable}. A refused check is ok=false with its code, not an error.
        tradable: the instrument in this portfolio, as check_tradable answers it.
        side: buy|sell; type: market|limit|stop|stop_limit|trailing_stop; give qty or
        notional (market only). Needs read. day_trade (optional, default false): true marks a buy to be closed
        within the same session (stocks and ETFs only, not crypto or FX); accepted only on a
        portfolio whose get_risk_limits shows
        day_trading, never on a sell (otherwise INVALID_ORDER, field day_trade). Such a
        buy stays within the day leverage (no cap on the number of day trades)."""
        params = {
            "portfolio_id": portfolio_id, "symbol": symbol, "side": side, "type": type,
            "qty": qty, "notional": notional, "limit_price": limit_price,
            "stop_price": stop_price, "trail_pct": trail_pct, "trail_amount": trail_amount,
            "day_trade": day_trade,
        }

        async def fn(ctx: ToolCtx) -> Any:
            pid = await _portfolio(ctx, portfolio_id, "read")
            await _not_an_option(ctx, symbol)
            req = _request(
                ctx, pid, symbol, side, type, qty=qty, notional=notional,
                limit_price=limit_price, stop_price=stop_price, trail_pct=trail_pct,
                trail_amount=trail_amount,
                day_trade=await _day_trade(ctx, pid, day_trade, side),
            )
            await ensure_instrument(ctx, req.symbol)
            tradable = await _tradable(ctx, pid, [req.symbol])
            result = await engine.preview_order(ctx.session, ctx.qs, req, redis=ctx.redis)
            return {**to_jsonable(result), "tradable": next(iter(tradable.values()), None)}

        return await run_tool("preview_order", params, fn)

    @mcp.tool(structured_output=False)
    async def place_order(
        portfolio_id: str, symbol: str, side: str, type: str, qty: Num = None,
        notional: Num = None, limit_price: Num = None, stop_price: Num = None,
        trail_pct: Num = None, trail_amount: Num = None, tif: str = "gtc",
        client_order_id: str | None = None, valid_until: str | None = None,
        decision_id: int | None = None, day_trade: bool = False,
    ) -> CallToolResult:
        """Place an order; returns the order. side: buy|sell; type: market|limit|stop|
        stop_limit|trailing_stop; tif: gtc|day. Give qty, or notional for a market order;
        limit_price for limit/stop_limit, stop_price for stop/stop_limit, trail_pct or
        trail_amount for trailing_stop. A refused order is stored as rejected and returned
        as an error with its code (e.g. INSUFFICIENT_BUYING_POWER). Re-sending a
        client_order_id returns the same order (or the same error). Needs trade.
        An entry whose client_order_id is a proposal id (PROP-..., with -vN/-rN) is refused
        with DUPLICATE_PROPOSAL while the same proposal has an open or filled entry: never
        retry, check list_orders.
        valid_until (optional): an ISO 8601 datetime with an offset (e.g.
        2026-11-18T21:55:00+01:00) or "close" (today's regular session close of the
        market; not for crypto or FX). Still unfilled then, the order is canceled and becomes
        expired; a part already filled stands. decision_id (optional): the decision_id
        log_decision returned for the decision behind this order (yours only).
        day_trade (optional, default false): true marks a buy to be closed
        within the same session (stocks and ETFs only, not crypto or FX); accepted only on a
        portfolio whose get_risk_limits shows
        day_trading, never on a sell (otherwise INVALID_ORDER, field day_trade). Such a
        buy stays within the day leverage (no cap on the number of day trades)."""
        params = {
            "portfolio_id": portfolio_id, "symbol": symbol, "side": side, "type": type,
            "qty": qty, "notional": notional, "limit_price": limit_price,
            "stop_price": stop_price, "trail_pct": trail_pct, "trail_amount": trail_amount,
            "tif": tif, "client_order_id": client_order_id, "valid_until": valid_until,
            "decision_id": decision_id, "day_trade": day_trade,
        }

        async def fn(ctx: ToolCtx) -> Any:
            pid = await _portfolio(ctx, portfolio_id, "trade")
            await _not_an_option(ctx, symbol)
            req = _request(
                ctx, pid, symbol, side, type, qty=qty, notional=notional,
                limit_price=limit_price, stop_price=stop_price, trail_pct=trail_pct,
                trail_amount=trail_amount, tif=tif, client_order_id=client_order_id,
                valid_until=valid_until, decision_id=await _decision(ctx, decision_id),
                day_trade=await _day_trade(ctx, pid, day_trade, side),
            )
            await ensure_instrument(ctx, req.symbol)
            order = await engine.place_order(ctx.session, ctx.qs, req, redis=ctx.redis)
            return await _loaded(ctx, order)

        return await run_tool("place_order", params, fn, commit_on_error=True)

    @mcp.tool(structured_output=False)
    async def place_bracket_order(
        portfolio_id: str, symbol: str, side: str, qty: Num = None, take_profit: Num = None,
        stop_loss: Num = None, type: str = "market", limit_price: Num = None, tif: str = "gtc",
        client_order_id: str | None = None, valid_until: str | None = None,
        decision_id: int | None = None, day_trade: bool = False,
    ) -> CallToolResult:
        """Entry (market or limit) plus a take_profit limit and a stop_loss stop exit, in one
        OCO group, both reduce_only and held until the entry fills. Returns
        [entry, take_profit, stop_loss]. For a buy: take_profit > entry > stop_loss.
        Needs trade. A client_order_id that is a proposal id (PROP-..., with -vN/-rN) is
        refused with DUPLICATE_PROPOSAL while the same proposal has an open or filled entry:
        never retry, check list_orders. valid_until (optional, the entry only): an ISO 8601
        datetime with an offset or "close" (today's regular session close of the market; not for crypto or FX).
        An entry still unfilled then is canceled and becomes expired, with its exits; if
        part of it filled, the exits keep protecting that part with their own tif.
        decision_id (optional): your decision behind it (log_decision), on all three.
        day_trade (optional, default false): true marks the buy entry to be closed
        within the same session (stocks and ETFs only, not crypto or FX); accepted only on a
        portfolio whose get_risk_limits shows
        day_trading, never on a sell (otherwise INVALID_ORDER, field day_trade). Such a
        buy stays within the day leverage (no cap on the number of day trades)."""
        params = {
            "portfolio_id": portfolio_id, "symbol": symbol, "side": side, "qty": qty,
            "take_profit": take_profit, "stop_loss": stop_loss, "type": type,
            "limit_price": limit_price, "tif": tif, "client_order_id": client_order_id,
            "valid_until": valid_until, "decision_id": decision_id, "day_trade": day_trade,
        }

        async def fn(ctx: ToolCtx) -> Any:
            pid = await _portfolio(ctx, portfolio_id, "trade")
            req = _request(
                ctx, pid, symbol, side, type, qty=_required(qty, "qty"),
                limit_price=limit_price, tif=tif, client_order_id=client_order_id,
                valid_until=valid_until, decision_id=await _decision(ctx, decision_id),
                day_trade=await _day_trade(ctx, pid, day_trade, side),
            )
            tp = _required(parse_decimal(take_profit, "take_profit"), "take_profit")
            sl = _required(parse_decimal(stop_loss, "stop_loss"), "stop_loss")
            await ensure_instrument(ctx, req.symbol)
            orders = await engine.place_bracket_order(
                ctx.session, ctx.qs, req, take_profit=tp, stop_loss=sl, redis=ctx.redis
            )
            return await _loaded(ctx, orders)

        return await run_tool("place_bracket_order", params, fn, commit_on_error=True)

    @mcp.tool(structured_output=False)
    async def place_oco_order(
        portfolio_id: str, symbol: str, side: str, qty: Num = None, a: dict | None = None,
        b: dict | None = None, tif: str = "gtc", decision_id: int | None = None,
    ) -> CallToolResult:
        """Two resting orders (same symbol, side, qty) in one OCO group: when one fills the
        other is canceled. a and b: {type: limit|stop|stop_limit, limit_price?,
        stop_price?}; market legs are not allowed. If either leg is refused both are
        stored as rejected. Returns [a, b]. Needs trade. decision_id (optional): your
        decision behind it (log_decision), on both legs."""
        params = {
            "portfolio_id": portfolio_id, "symbol": symbol, "side": side, "qty": qty,
            "a": a, "b": b, "tif": tif, "decision_id": decision_id,
        }

        async def fn(ctx: ToolCtx) -> Any:
            pid = await _portfolio(ctx, portfolio_id, "trade")
            did = await _decision(ctx, decision_id)
            leg_a = _oco_leg(ctx, pid, "a", a, symbol, side, qty, tif, did)
            leg_b = _oco_leg(ctx, pid, "b", b, symbol, side, qty, tif, did)
            await ensure_instrument(ctx, leg_a.symbol)
            orders = await engine.place_oco_order(
                ctx.session, ctx.qs, leg_a, leg_b, redis=ctx.redis
            )
            return await _loaded(ctx, orders)

        return await run_tool("place_oco_order", params, fn, commit_on_error=True)

    @mcp.tool(structured_output=False)
    async def modify_order(
        order_id: str, qty: Num = None, limit_price: Num = None, stop_price: Num = None,
        trail_pct: Num = None, trail_amount: Num = None,
    ) -> CallToolResult:
        """Change an open (pending/queued/held) order's qty or prices; the type cannot
        change. The risk checks run again; a refused change is an error and leaves the
        order as it was. Returns the order. Needs trade."""
        params = {
            "order_id": order_id, "qty": qty, "limit_price": limit_price,
            "stop_price": stop_price, "trail_pct": trail_pct, "trail_amount": trail_amount,
        }

        async def fn(ctx: ToolCtx) -> Any:
            changes = {
                "qty": parse_decimal(qty, "qty"),
                "limit_price": parse_decimal(limit_price, "limit_price"),
                "stop_price": parse_decimal(stop_price, "stop_price"),
                "trail_pct": parse_decimal(trail_pct, "trail_pct"),
                "trail_amount": parse_decimal(trail_amount, "trail_amount"),
            }
            order = await _order(ctx, order_id, "trade")
            order = await engine.modify_order(
                ctx.session, ctx.qs, order.id, **changes, redis=ctx.redis
            )
            return await _loaded(ctx, order)

        return await run_tool("modify_order", params, fn)

    @mcp.tool(structured_output=False)
    async def cancel_order(order_id: str) -> CallToolResult:
        """Cancel an open order (a bracket entry takes its exits with it). Returns the
        order. Needs trade."""

        async def fn(ctx: ToolCtx) -> Any:
            order = await _order(ctx, order_id, "trade")
            order = await engine.cancel_order(ctx.session, order.id, by=SOURCE)
            return await _loaded(ctx, order)

        return await run_tool("cancel_order", {"order_id": order_id}, fn)

    @mcp.tool(structured_output=False)
    async def cancel_all_orders(portfolio_id: str, symbol: str | None = None) -> CallToolResult:
        """Cancel every open order of the portfolio (only `symbol`'s, if given):
        {"canceled": n}. Needs trade."""

        async def fn(ctx: ToolCtx) -> Any:
            pid = await _portfolio(ctx, portfolio_id, "trade")
            n = await engine.cancel_all_orders(
                ctx.session, pid, _str(symbol, "symbol"), by=SOURCE
            )
            return {"canceled": n}

        params = {"portfolio_id": portfolio_id, "symbol": symbol}
        return await run_tool("cancel_all_orders", params, fn)

    @mcp.tool(structured_output=False)
    async def get_order(order_id: str) -> CallToolResult:
        """One order with its fills: {...order, fills: [{id, qty, price, fee_amount,
        fee_currency, quote_*, created_at, ...}]}. Needs read."""

        async def fn(ctx: ToolCtx) -> Any:
            order = await _order(ctx, order_id, "read")
            return {**order_dto(order), "fills": await _fills(ctx, order.id)}

        return await run_tool("get_order", {"order_id": order_id}, fn)

    @mcp.tool(structured_output=False)
    async def list_orders(
        portfolio_id: str | None = None, status: str | list[str] | None = None,
        limit: int | str | None = 100,
    ) -> CallToolResult:
        """The portfolio's orders, newest first (without portfolio_id: the orders of all
        your portfolios). status: one of new, held, queued, pending, triggered,
        partially_filled, filled, canceled, rejected, expired, or a list of them; "open"
        = every order not final yet. limit: 1..500 (default 100). Needs read."""
        params = {"portfolio_id": portfolio_id, "status": status, "limit": limit}
        return await run_tool("list_orders", params,
                              lambda ctx: _list_orders(ctx, portfolio_id, status, limit))

    @mcp.tool(structured_output=False)
    async def close_position(
        portfolio_id: str, symbol: str, qty: Num = None, decision_id: int | None = None,
    ) -> CallToolResult:
        """Close a position (or `qty` of it) with a reduce_only market order on the
        opposite side; the symbol's open bracket exits are canceled, and its exits that
        are not reduce_only (an OCO, a stop placed alone): all of them on a full close,
        those larger than the quantity left on a partial one (activity
        order.exits_canceled). Returns the order. Needs trade. decision_id (optional):
        your decision behind it (log_decision)."""
        params = {"portfolio_id": portfolio_id, "symbol": symbol, "qty": qty,
                  "decision_id": decision_id}

        async def fn(ctx: ToolCtx) -> Any:
            pid = await _portfolio(ctx, portfolio_id, "trade")
            sym = _str(symbol, "symbol", required=True)
            did = await _decision(ctx, decision_id)
            order = await engine.close_position(
                ctx.session, ctx.qs, pid, sym, parse_decimal(qty, "qty"),  # type: ignore[arg-type]
                source=SOURCE, agent_id=str(ctx.agent_id), redis=ctx.redis, decision_id=did,
            )
            return await _loaded(ctx, order)

        return await run_tool("close_position", params, fn, commit_on_error=True)

    @mcp.tool(structured_output=False)
    async def close_all_positions(
        portfolio_id: str, decision_id: int | None = None,
    ) -> CallToolResult:
        """Close every open position with reduce_only market orders; returns the orders
        (a refused close is returned with status rejected, not raised). Needs trade.
        decision_id (optional): your decision behind it (log_decision), on every order."""

        async def fn(ctx: ToolCtx) -> Any:
            pid = await _portfolio(ctx, portfolio_id, "trade")
            did = await _decision(ctx, decision_id)
            orders = await engine.close_all_positions(
                ctx.session, ctx.qs, pid, source=SOURCE, agent_id=str(ctx.agent_id),
                redis=ctx.redis, decision_id=did,
            )
            return await _loaded(ctx, orders)

        params = {"portfolio_id": portfolio_id, "decision_id": decision_id}
        return await run_tool("close_all_positions", params, fn, commit_on_error=True)
