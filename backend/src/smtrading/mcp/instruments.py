"""On-demand instruments for MCP tools (instruments.discovery at the MCP layer).

Tools that resolve symbols for an agent call `ensure_instrument(s)` before the engine or
the router looks the symbol up. A missing symbol is discovered in its own session and
committed at once, so the instrument stays even if the tool then fails (e.g. a rejected
order). An existing row (active or not) is left to the tool's normal path.
"""

import asyncio
import logging
from typing import Any

from sqlalchemy import select

from smtrading.agents.models import Agent
from smtrading.common.errors import SMTError
from smtrading.events import dispatch_post_commit
from smtrading.instruments.discovery import discover
from smtrading.instruments.models import Instrument
from smtrading.instruments.service import canonical_symbol
from smtrading.mcp.runtime import ToolCtx, get_runtime

log = logging.getLogger("smtrading.mcp")

# the tools that take many symbols (check_tradable, get_quote): the unknown ones discovered
# DISCOVER_CONCURRENCY at a time, for at most the cap the tool gives (revisione velocità
# 15/12/2026: one after the other, 50 European ETFs took 7.8 s against Paperclip's ~10 s)
DISCOVER_CONCURRENCY = 4
DISCOVER_CAP_S = 4.0
_discovering: set[asyncio.Task] = set()  # discoveries past a tool's cap, finishing in the background


async def _missing(ctx: ToolCtx, symbols: list[str]) -> list[str]:
    wanted = list(dict.fromkeys(canonical_symbol(s) for s in symbols))
    known = set(await ctx.session.scalars(
        select(Instrument.symbol).where(Instrument.symbol.in_(wanted))))
    return [s for s in wanted if s not in known]


async def ensure_instruments(ctx: ToolCtx, symbols: Any) -> None:
    """Discover the missing symbols in order; the first refusal is raised (SMTError)."""
    if not isinstance(symbols, list):
        return
    syms = [s for s in symbols if isinstance(s, str) and s.strip()]
    if not syms or ctx.router is None:
        return
    missing = await _missing(ctx, syms)
    if not missing:
        return
    name = await ctx.session.scalar(select(Agent.name).where(Agent.id == ctx.agent_id))
    runtime = get_runtime()
    for sym in missing:
        async with runtime.sessionmaker() as session:
            await discover(
                session, ctx.router, sym, actor=f"auto:{name or ctx.agent_id}",
                agent_id=ctx.agent_id, redis=ctx.redis,
            )
            await session.commit()
            await dispatch_post_commit(session, runtime.redis)


async def ensure_instrument(ctx: ToolCtx, symbol: Any) -> None:
    await ensure_instruments(ctx, [symbol])


def _finished(task: asyncio.Task) -> None:
    _discovering.discard(task)
    if not task.cancelled() and (exc := task.exception()) is not None and not isinstance(exc, SMTError):
        log.warning("instrument discovery in the background failed: %s", type(exc).__name__)


async def discover_many(ctx: ToolCtx, symbols: Any, *, cap_s: float
                        ) -> tuple[dict[str, SMTError], set[str]]:
    """Discover the symbols the catalog lacks (one catalog read for all of them),
    DISCOVER_CONCURRENCY at a time, each in its own session committed at once, for at most
    `cap_s` seconds. Returns (canonical symbol -> its refusal, the canonical symbols still
    being discovered at the cap: they go on in the background and are in the catalog at the
    next call). An error other than a refusal is raised, as `ensure_instruments` does."""
    if not isinstance(symbols, list):
        return {}, set()
    syms = [s for s in symbols if isinstance(s, str) and s.strip()]
    if not syms or ctx.router is None:
        return {}, set()
    missing = await _missing(ctx, syms)
    if not missing:
        return {}, set()
    name = await ctx.session.scalar(select(Agent.name).where(Agent.id == ctx.agent_id))
    runtime = get_runtime()
    gate = asyncio.Semaphore(DISCOVER_CONCURRENCY)

    async def one(sym: str) -> None:
        async with gate, runtime.sessionmaker() as session:
            await discover(
                session, ctx.router, sym, actor=f"auto:{name or ctx.agent_id}",
                agent_id=ctx.agent_id, redis=ctx.redis,
            )
            await session.commit()
            await dispatch_post_commit(session, runtime.redis)

    tasks = {sym: asyncio.create_task(one(sym)) for sym in missing}
    done, _ = await asyncio.wait(tasks.values(), timeout=max(0.0, cap_s))
    refused: dict[str, SMTError] = {}
    pending: set[str] = set()
    failure: BaseException | None = None
    for sym, task in tasks.items():
        if task not in done:
            pending.add(sym)
            _discovering.add(task)
            task.add_done_callback(_finished)
        elif isinstance(exc := task.exception(), SMTError):
            refused[sym] = exc
        elif exc is not None and failure is None:
            failure = exc
    if failure is not None:
        raise failure
    return refused, pending
