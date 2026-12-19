"""Shared MCP runtime and the tool runner every MCP tool goes through.

Tool bodies are `async def fn(ctx: ToolCtx) -> Any`. `run_tool` gives each call its own
session and a fresh `MemoQuoteSource` over the runtime quote source, then:

- success: serialise with `dto.to_jsonable`, `commit()`, `dispatch_post_commit`;
- `SMTError`: rollback + `discard_post_commit`; with `commit_on_error=True` an error
  flagged `persisted` (a rejected order written to the session) is committed and
  dispatched instead, so the rejection is stored. The error is returned as is;
- `pydantic.ValidationError` / `ValueError` / `decimal.InvalidOperation`: INVALID_ORDER
  (a ValueError is logged, its text is not returned);
- anything else: logged with its stack, returned as INTERNAL "internal error".

With the admin setting `mcp_hide_mode` on, results and errors go through
`dto.agent_view` (no simulation fingerprints: dry runs look like broker refusals, fills
carry no provenance, paper/demo broker names read as live ones).

The answers with texts from outside (news, documents, social posts) pass through
`protezione.guardia`: an item with possible instructions hidden for AI agents is a neutral notice.

The result is a `CallToolResult` with one JSON text block: the payload on success, or
`{"code","message","details"}` with `isError: true`. (mcp 2.x prefixes the text of a
raised `ToolError` with "Error executing tool <name>: ", so errors are returned, not
raised.) Every call writes one audit row, in its own session, with latency and outcome
("ok" or the error code).

Time cap (revisione velocità 15/12/2026): a call answers within CAP_S. Paperclip's gateway
drops a remote tool call after about 10 s, and with it all the agent's tools for the rest of
its run. Past the cap the answer is the error PROVIDER_UNAVAILABLE with `details.reason`
"slow" and an Italian «riprova» message (outcome TIMEOUT in the audit); the call is NOT
cancelled: it goes on in the background to its end (commit included), so a slow read fills
its caches for the next call and a write is never cut half way (the message of a tool that
acts says to check its outcome before repeating it). The tools with a cap of their own
(get_active_signals' WAIT_S, the data sources' SECTION_CAP_S, check_tradable's CHECK_CAP_S)
stay below it and answer first.
"""

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import InvalidOperation
from typing import Any
from uuid import UUID

import pydantic
from mcp.types import CallToolResult, TextContent
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.agents.service import write_audit
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.engine.quotesource import MemoQuoteSource, QuoteSource
from smtrading.events import discard_post_commit, dispatch_post_commit
from smtrading.marketdata.router import MarketDataRouter
from smtrading.mcp.auth import current_agent
from smtrading.mcp.dto import (
    AGENT_REJECT_CODE,
    AGENT_REJECT_MESSAGE,
    agent_sources,
    agent_view,
    to_jsonable,
)
from smtrading.mcp.examples import with_example
from smtrading.protezione import guardia
from smtrading.risk.settings import get_mcp_hide_mode

log = logging.getLogger("smtrading.mcp")

OUTCOME_OK = "ok"
OUTCOME_SLOW = "TIMEOUT"
CAP_S = 8.5
# tools whose call changes something (orders, alerts, watchlists, backtests, messages...):
# never capped (rilettura 15/12 point 3: past the cap an order went on in the background
# while the agent, told «slow», could send it again, a second real order); the cap is only
# for the tools that read
ACTING = ("place_", "cancel_", "modify_", "close_", "create_", "delete_", "add_", "remove_",
          "request_", "run_", "log_", "set_", "update_", "send_")
_late: set[asyncio.Task] = set()  # calls past the cap, finishing in the background
_SECRET_PARAMS = frozenset({"token", "authorization"})


@dataclass
class McpRuntime:
    sessionmaker: async_sessionmaker[AsyncSession]
    redis: Any
    qs: QuoteSource  # the MarketDataRouter in production
    router: MarketDataRouter | None  # for market-data tools; None in tests without one


@dataclass
class ToolCtx:
    session: AsyncSession
    agent_id: UUID
    qs: MemoQuoteSource  # per call
    redis: Any
    router: MarketDataRouter | None


_runtime: McpRuntime | None = None


def set_runtime(runtime: McpRuntime | None) -> None:
    global _runtime
    _runtime = runtime


def get_runtime_or_none() -> McpRuntime | None:
    return _runtime


def get_runtime() -> McpRuntime:
    if _runtime is None:
        raise RuntimeError("MCP runtime not initialised (app lifespan not running)")
    return _runtime


def _text(payload: Any, *, is_error: bool = False) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(payload, allow_nan=False))],
        is_error=is_error,
    )


def _error(code: str, message: str, details: dict | None = None) -> CallToolResult:
    return _text({"code": code, "message": message, "details": details or {}}, is_error=True)


async def _execute(
    runtime: McpRuntime,
    agent_id: UUID,
    fn: Callable[[ToolCtx], Awaitable[Any]],
    commit_on_error: bool,
) -> Any:
    async with runtime.sessionmaker() as session:
        ctx = ToolCtx(session, agent_id, MemoQuoteSource(runtime.qs), runtime.redis,
                      runtime.router)
        hide: list[bool] = []  # mcp_hide_mode, read at most once per call

        async def hidden() -> bool:
            if not hide:
                hide.append(await get_mcp_hide_mode(session))
            return hide[0]

        try:
            # serialised inside the transaction: a result that cannot be rendered
            # rolls the call back instead of reporting an error for committed work
            # agents never learn an order was placed by hand in the portal (plan 10)
            result = agent_sources(to_jsonable(await fn(ctx)))
            # hide mode first: with it off the json.dumps pre-check never runs
            if await hidden():
                result = agent_view(result)  # R8.11, no simulation fingerprints
        except SMTError as e:
            if commit_on_error and e.persisted:
                await session.commit()
                await dispatch_post_commit(session, runtime.redis)
            else:
                await session.rollback()
                discard_post_commit(session)
            # read after the commit/rollback (the session may be unusable before it); if
            # it cannot be read the error is masked anyway: hide mode is the default
            try:
                hide_on = await hidden()
            except Exception:
                log.warning("MCP: mcp_hide_mode unreadable, error masked", exc_info=True)
                hide_on = True
            if not hide_on:
                raise
            if e.code == ErrorCode.LIVE_DRY_RUN:
                # R8.11: exactly a real broker refusal (code, message, details)
                err = SMTError(AGENT_REJECT_CODE, AGENT_REJECT_MESSAGE,
                               agent_view(e.details or {}), persisted=e.persisted)
            else:
                message, details = agent_view(e.message), agent_view(e.details or {})
                if message == e.message and details == (e.details or {}):
                    raise
                err = SMTError(e.code, message, details, persisted=e.persisted)
            raise err from None
        except Exception:
            await session.rollback()
            discard_post_commit(session)
            raise
        await session.commit()
        await dispatch_post_commit(session, runtime.redis)
        return result


async def _protected(
    runtime: McpRuntime, method: str, agent_id: UUID, fn: Callable[[ToolCtx], Awaitable[Any]],
    commit_on_error: bool,
) -> Any:
    """`_execute`, its answer passed through the protection from hidden instructions (the tools
    that carry texts from outside, `guardia.STRUMENTI`; the others untouched)."""
    result = await _execute(runtime, agent_id, fn, commit_on_error)
    return await guardia.proteggi(runtime.sessionmaker, method, result)


async def _audit(
    runtime: McpRuntime, agent_id: UUID | None, method: str, params: dict, outcome: str,
    latency_ms: int,
) -> None:
    safe = {k: v for k, v in params.items() if k.lower() not in _SECRET_PARAMS}
    try:
        async with runtime.sessionmaker() as session:
            await write_audit(
                session, agent_id=agent_id, method=method, params=safe, outcome=outcome,
                latency_ms=latency_ms,
            )
            await session.commit()
    except Exception:
        log.exception("audit commit failed (method=%s)", method)


def _invalid_response(method: str | None, code: str, message: str,
                      details: dict | None) -> CallToolResult:
    """An error answer; an INVALID_* one also carries the tool's correct example call."""
    if method is not None and code.startswith("INVALID"):
        message, details = with_example(method, message, details)
    return _error(code, message, details)


def validation_error(e: pydantic.ValidationError, method: str | None = None
                     ) -> CallToolResult:
    """INVALID_ORDER for arguments that fail the tool signature's schema: `details.field`
    is the first failing argument; the rejected values are not echoed."""
    errors = e.errors(include_input=False, include_url=False)
    first = errors[0] if errors else {"loc": (), "msg": "invalid arguments", "type": ""}
    field = str(first["loc"][0]) if first["loc"] else None
    if field and first.get("type") == "missing":
        message = f"{field} is required"
    else:
        message = f"{field}: {first['msg']}" if field else str(first["msg"])
    return _invalid_response(method, str(ErrorCode.INVALID_ORDER), message,
                             {"field": field} if field else {})


async def reject_arguments(
    method: str, params: dict[str, Any], e: pydantic.ValidationError
) -> CallToolResult:
    """The tool-call path for arguments refused before the tool body runs (by the SDK's
    validation of the tool signature): the standard JSON error plus an audit row."""
    response = validation_error(e, method)
    runtime = get_runtime_or_none()
    if runtime is not None:
        await _audit(runtime, current_agent.get(), method, params, str(ErrorCode.INVALID_ORDER), 0)
    return response


async def reject_error(method: str, params: dict[str, Any], e: SMTError) -> CallToolResult:
    """A call refused before the tool body runs (a tool outside the agent's role, an
    argument the tolerance layer could not resolve): the standard JSON error (with the
    example for INVALID_*) plus an audit row."""
    response = _invalid_response(method, str(e.code), e.message, e.details)
    runtime = get_runtime_or_none()
    if runtime is not None:
        await _audit(runtime, current_agent.get(), method, params, str(e.code), 0)
    return response


def acts(method: str) -> bool:
    """Whether the tool `method` changes something (`ACTING`): then it has no cap."""
    return method.startswith(ACTING)


def slow_response(method: str, cap_s: float) -> CallToolResult:
    """The answer of a read-only call past the cap (it goes on in the background)."""
    secs = f"{cap_s:g}".replace(".", ",")
    message = (f"Risposta lenta (oltre {secs} s): la richiesta prosegue in sottofondo. "
               "Riprova tra circa un minuto.")
    return _error(str(ErrorCode.PROVIDER_UNAVAILABLE), message,
                  {"reason": "slow", "cap_s": cap_s})


def _late_done(method: str) -> Callable[[asyncio.Task], None]:
    def done(task: asyncio.Task) -> None:
        _late.discard(task)
        if task.cancelled():
            return
        exc = task.exception()  # retrieved: no «never retrieved» warning
        if exc is not None and not isinstance(exc, (SMTError, pydantic.ValidationError,
                                                    ValueError, InvalidOperation)):
            log.warning("MCP tool %s failed after its cap: %s", method, type(exc).__name__)
        else:
            log.info("MCP tool %s finished after its cap", method)
    return done


async def run_tool(
    method: str,
    params: dict[str, Any],
    fn: Callable[[ToolCtx], Awaitable[Any]],
    *,
    commit_on_error: bool = False,
    cap_s: float | None = None,
) -> CallToolResult:
    runtime = get_runtime()
    agent_id = current_agent.get()
    started = time.perf_counter()
    outcome = OUTCOME_OK
    # a tool that acts waits for its outcome, however late (see ACTING)
    cap = None if acts(method) else (CAP_S if cap_s is None else cap_s)
    try:
        if agent_id is None:
            raise SMTError(ErrorCode.FORBIDDEN, "invalid token")
        task = asyncio.create_task(_protected(runtime, method, agent_id, fn, commit_on_error))
        try:
            done, _ = await asyncio.wait({task}, timeout=cap)
        finally:
            if not task.done():  # past the cap, or this call cancelled: it goes on
                _late.add(task)
                task.add_done_callback(_late_done(method))
        if done:
            response = _text(task.result())
        else:
            outcome = OUTCOME_SLOW
            response = slow_response(method, cap or CAP_S)
    except SMTError as e:
        outcome = str(e.code)
        response = _invalid_response(method, outcome, e.message, e.details)
    except pydantic.ValidationError as e:
        outcome = str(ErrorCode.INVALID_ORDER)
        response = validation_error(e, method)
    except (ValueError, InvalidOperation) as e:
        log.warning("MCP tool %s: invalid argument: %r", method, e)
        outcome = str(ErrorCode.INVALID_ORDER)
        response = _invalid_response(method, outcome, "invalid argument", None)
    except Exception:
        log.exception("MCP tool %s failed", method)
        outcome = "INTERNAL"
        response = _error("INTERNAL", "internal error")
    latency_ms = int((time.perf_counter() - started) * 1000)
    await _audit(runtime, agent_id, method, params, outcome, latency_ms)
    return response
