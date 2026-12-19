"""get_active_signals: the approved strategies' entry and exit signals now, in one call (read only).

Built on the «Segnali» page's computation (signals.service through the cached answer of
GET /api/signals, `admin.routes_signals.cached_body`): a fresh answer is reused, a stale one
(at most KEEP_S old) is served at once and recomputed in the background, so a call never
reads every symbol from the providers. `as_of` says when it was computed. When no fresh answer
is cached and none of the asked portfolios has a strategy (approved or lab), the answer is
empty at once (`as_of` now): nothing is computed for them. On a cold cache (nothing cached)
the call waits for the computation at most WAIT_S (`cached_body_within`): past it the answer is
empty with `computing: true` and a note to call again in about a minute, while the computation
(one, shared with the page) goes on in the background and fills the cache. A tool call past
the about 10 s Paperclip limit drops all the agent's tools for the rest of its run.

A signal is an entry (`triggered_now` of the entry rule, its filters included) or an exit
(the exit rule fires while the portfolio holds the symbol). `held` / `qty` say whether the
portfolio already holds the symbol (an entry on a held symbol is not a new position) and
`open_entry` whether a buy entry order is already resting. Lab strategies (type "lab") give
their code's signal of the last night (`on` "nightly signal": buy = entry, sell = exit while
held; no «se chiudesse ora» during the day). Without portfolio_id: every
portfolio of the agent (read permission). Strategies not "ok" (incomplete data,
unsupported type) are counted in `not_evaluated`. One symbol that could not be read makes its whole
strategy incomplete, though each symbol is computed alone: the exits of the held symbols (18/12/2026)
and the entries of the symbols (19/12, owner: no purchase or sale may be lost) that were evaluated
(value and threshold present) are given all the same, marked `incomplete`. `not_evaluated_strategies`
(only when there are any) names what is missing: {strategy_id, status, symbols not evaluated, held:
those of them the portfolio holds, whose exit cannot be told}, and the note then says what the mark
means. A lab strategy that is incomplete has no values: no entry from it.
"""

from datetime import UTC, datetime
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult
from sqlalchemy import select

from smtrading.agents.service import agent_portfolio_ids, require_permission
from smtrading.mcp.dto import parse_uuid
from smtrading.mcp.runtime import ToolCtx, get_runtime, run_tool
from smtrading.portfolios.models import Portfolio
from smtrading.signals.service import portfolios_with_strategies

NOTE = ("Signals of the approved strategies on the newest data (the forming bar when the market is "
        "open, else the last closed bar). Check one with get_indicators / get_bars only when needed; "
        "the risk checks still apply to every order.")


INCOMPLETE_NOTE = (" incomplete: true = this signal is valid (its symbol was read and evaluated), but other symbols "
                   "of the same strategy could not be read: they are in not_evaluated_strategies, and a better "
                   "entry may be among them.")

# the most a call waits for a cold-cache computation (18-23 s, up to 47 s): past the about 10 s
# Paperclip limit on a remote MCP tool call the agent loses all its tools for the rest of its run
# (measured 06/12: «Remote MCP tool call timed out» after 10.2 s); below run_tool's CAP_S (8.5 s),
# with the reads before the wait (up to 0.4 s measured), so this answer comes first
WAIT_S = 7.5
COMPUTING_NOTE = ("I segnali si stanno ancora calcolando (nessuna risposta recente in cache): il "
                  "calcolo prosegue in background. Richiama get_active_signals tra circa un minuto: "
                  "la risposta sarà immediata.")


LAB_ENTRY_RULE = "Segnale d'ingresso del codice"
LAB_ON = "nightly signal"  # lab strategies: the code's signal computed after the last close


def _entry(sym: dict, lab: bool = False) -> dict:
    now = sym.get("value_now")
    if lab:
        return {"side": "entry", "rule": LAB_ENTRY_RULE, "value": None, "threshold": None,
                "distance": None, "on": LAB_ON, "filters": []}
    return {"side": "entry", "rule": f"{sym.get('indicator')} {sym.get('direction')} threshold",
            "value": now if now is not None else sym.get("value_closed"),
            "threshold": sym.get("threshold"), "distance": sym.get("distance"),
            "on": "forming bar" if now is not None else "closed bar",
            "filters": sym.get("filters") or []}


def _exit(sym: dict, lab: bool = False) -> dict:
    ex = sym["exit"]
    on = LAB_ON if lab else "forming bar" if sym.get("value_now") is not None else "closed bar"
    return {"side": "exit", "rule": ex.get("rule"), "value": ex.get("value"),
            "threshold": ex.get("threshold"), "distance": ex.get("distance"), "on": on}


def _evaluated(sym: dict) -> bool:
    return sym.get("value_closed") is not None and sym.get("threshold") is not None


def _missing(s: dict) -> dict:
    """A strategy not "ok": the symbols without a value, and the held ones whose exit cannot be told."""
    held, symbols = [], []
    for sym in s.get("symbols", []):
        if sym.get("position"):
            if (sym.get("exit") or {}).get("triggered") is None:
                held.append(sym["symbol"])
                symbols.append(sym["symbol"])
        elif not _evaluated(sym):
            symbols.append(sym["symbol"])
    for u in s.get("unread", []):  # a strategy that cannot be computed has no rows
        symbols.append(u["symbol"])
        if u.get("held"):
            held.append(u["symbol"])
    return {"strategy_id": s.get("ref"), "status": s.get("status"), "symbols": symbols, "held": held}


def active_signals(body: dict, portfolios: dict[str, Portfolio]) -> dict:
    """The tool's answer from the signals answer, limited to `portfolios` (id -> Portfolio)."""
    out = []
    for group in body.get("portfolios", []):
        p = portfolios.get(str(group.get("portfolio_id")))
        if p is None:
            continue
        strategies, watched, not_evaluated, signals = 0, set(), [], []
        for s in group.get("strategies", []):
            strategies += 1
            lab = s.get("type") == "lab"
            incomplete = s.get("status") != "ok"
            if incomplete:
                not_evaluated.append(_missing(s))
            for sym in s.get("symbols", []):
                if not incomplete:
                    watched.add(sym["symbol"])
                pos = sym.get("position")
                found = []
                if sym.get("triggered_now") and (not incomplete or _evaluated(sym)):
                    found.append(_entry(sym, lab))
                if pos and (sym.get("exit") or {}).get("triggered"):
                    found.append(_exit(sym, lab))
                for f in found:
                    signals.append({
                        "strategy_id": s.get("ref"), "strategy": s.get("name"), "type": s.get("type"),
                        "timeframe": s.get("timeframe"), "symbol": sym["symbol"], **f,
                        "last": sym.get("last"), "bar_time": sym.get("as_of"),
                        "held": pos is not None, "qty": pos.get("qty") if pos else None,
                        "open_entry": bool(sym.get("open_entry")),
                        **({"incomplete": True} if incomplete else {}),
                    })
        signals.sort(key=lambda x: (x["side"] != "exit", x["held"], x["strategy_id"] or "", x["symbol"]))
        out.append({"portfolio_id": str(p.id), "portfolio": p.name, "code": p.code,
                    "strategies": strategies, "not_evaluated": len(not_evaluated),
                    "symbols_watched": len(watched), "signals_now": len(signals), "signals": signals,
                    **({"not_evaluated_strategies": not_evaluated} if not_evaluated else {})})
    marked = any(x.get("incomplete") for p in out for x in p["signals"])
    return {"as_of": body.get("as_of"), "portfolios": out, "note": NOTE + (INCOMPLETE_NOTE if marked else "")}


async def _get_active_signals(ctx: ToolCtx, portfolio_id: Any) -> dict:
    # the admin module imports mcp.dto
    from smtrading.admin.routes_signals import _fresh, cached_body_within, cached_signals

    pid = parse_uuid(portfolio_id, "portfolio_id")
    if pid is not None:
        await require_permission(ctx.session, ctx.agent_id, pid, "read")
        ids = [pid]
    else:
        ids = await agent_portfolio_ids(ctx.session, ctx.agent_id)
    rows = {str(p.id): p for p in await ctx.session.scalars(select(Portfolio).where(Portfolio.id.in_(ids)))} \
        if ids else {}
    if not rows:
        return active_signals({"portfolios": []}, {})
    now = datetime.now(UTC)
    cached = await cached_signals(ctx.redis)
    if (cached is None or not _fresh(cached, now)) and \
            not {str(p) for p in await portfolios_with_strategies(ctx.session, now)} & set(rows):
        # nothing to compute for these portfolios (e.g. the Laboratorio without lab strategies):
        # no market data, no recomputation of the other portfolios' signals
        return active_signals({"as_of": now.isoformat(), "portfolios": []}, rows)
    body = await cached_body_within(ctx.redis, get_runtime().sessionmaker, ctx.router, WAIT_S)
    if body is None:  # still computing after WAIT_S: it goes on in the background
        return {**active_signals({"as_of": None, "portfolios": []}, rows), "computing": True,
                "note": COMPUTING_NOTE}
    return active_signals(body, rows)


def register(mcp: MCPServer) -> None:
    @mcp.tool(structured_output=False)
    async def get_active_signals(portfolio_id: str | None = None) -> CallToolResult:
        """The approved strategies' signals NOW, in one call (the «Segnali» computation, cached: cheap,
        no provider requests per call). portfolio_id (id or code) optional: without it every portfolio
        you can read. Result: {as_of (when computed), portfolios: [{portfolio_id, portfolio, code,
        strategies, not_evaluated (incomplete data / unsupported type), symbols_watched, signals_now,
        signals: [{strategy_id (STR-…), strategy, type, timeframe, symbol, side (entry|exit), rule,
        value, threshold, distance (<= 0: past the threshold), on (forming bar|closed bar), filters
        (entry only: [{rule, value, threshold, passed}]), last, bar_time, held, qty, open_entry}]}],
        note}. Exits first. If the signals are still being computed (cold cache, rare) the answer comes
        within ~8 s with portfolios [] and computing true: call again in about a minute. An entry
        with held true or open_entry true is not a new position. Use
        get_indicators / get_bars only to check a signal or for context."""
        return await run_tool("get_active_signals", {"portfolio_id": portfolio_id},
                              lambda ctx: _get_active_signals(ctx, portfolio_id))
