"""get_digest: the local model's digests of the news for the agents (uso 4, spec 2026-12-11-riassunti-agenti), read
only.

Per symbol (default: the job's set for the agent: held in its portfolios, then their open proposals, then its
watchlists; at most MAX_SYMBOLS) the digest the
worker job `newsllm.riassunti` keeps in Redis for the window `giorno` (last 24 hours) or `intraday` (since midnight in
Rome): short Italian text and points with their sources (the model's, numbers and tickers verified against the
inputs), and the code's copies: the grave news with link, counts, market context, earnings and SEC filings. A symbol
without a digest is listed in `mancanti` (the agent uses get_news). Each answer adds to the served counts (what the
agent would have read against what it read: `riassunti.count_served`). Never an order signal."""

import logging
from datetime import UTC, datetime
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.instruments.service import canonical_symbol
from smtrading.mcp.runtime import ToolCtx, run_tool
from smtrading.mcp.tools_market import _symbols
from smtrading.newsllm import riassunti

log = logging.getLogger(__name__)

MAX_SYMBOLS = 60
NOTE = ("Riassunto del modello locale: un'opinione, non una fonte; numeri e simboli verificati contro le notizie, "
        "`gravi` ed `eventi` copiati dal database. Per il dettaglio, o per i simboli in `mancanti`, usa get_news. "
        "Mai un segnale d'ordine.")


async def _get_digest(ctx: ToolCtx, symbols: Any, finestra: Any) -> dict:
    fin = str(finestra or "giorno").strip().lower()
    if fin not in riassunti.FINESTRE:
        raise SMTError(ErrorCode.INVALID_ORDER, "finestra must be giorno or intraday", {"field": "finestra"})
    if symbols is not None:
        syms = list(dict.fromkeys(canonical_symbol(s) for s in _symbols(symbols)))
    else:  # the same set as the job's, for this agent: held, open proposals, watchlists (capped)
        syms = await riassunti.universe(ctx.session, agent_id=ctx.agent_id, limit=MAX_SYMBOLS)
    if len(syms) > MAX_SYMBOLS:
        raise SMTError(ErrorCode.INVALID_ORDER, f"at most {MAX_SYMBOLS} symbols per call", {"field": "symbols"})
    state = await riassunti.load_state(ctx.session)
    found = await riassunti.read(ctx.redis, fin, syms) if ctx.redis is not None and syms else {}
    digests = [found[s] for s in syms if s in found]
    for d in digests:
        d.pop("impronta", None)
    if digests and ctx.redis is not None:
        try:
            await riassunti.count_served(ctx.redis, datetime.now(UTC), digests)
        except Exception:  # the count never costs the answer
            log.debug("get_digest: served count not written", exc_info=True)
    return {"finestra": fin, "riassunti": digests, "mancanti": [s for s in syms if s not in found],
            "stato": state.get("stato") or "spento", "nota": NOTE}


def register(mcp: MCPServer) -> None:
    @mcp.tool(structured_output=False)
    async def get_digest(symbols: list[str] | None = None, finestra: str | None = "giorno") -> CallToolResult:
        """Digests of the news prepared by SMTrading's local model, to read instead of the raw get_news lists: per
        symbol (default: held in your portfolios, then their open proposals, then your watchlists; at most 60) for `finestra` "giorno" (last 24 hours,
        ready from 07:30 Rome) or "intraday" (since midnight Rome, refreshed at most hourly 09:00-22:00). Each digest:
        `testo` and `punti` (Italian, sources "n:<news id>" / "e:<event id>"), `tono`, `gravi` (the grave news with
        link, copied from the database), `conteggi`, `mercato`, `eventi` (earnings, SEC filings), `generato_at`,
        `misura` (characters saved). Symbols without one are in `mancanti`: use get_news for them. `stato` is the
        job's (attivo | spento | senza_modello). The model's opinion, numbers verified against the news: not a
        source, never an order signal. Read only."""
        params = {"symbols": symbols, "finestra": finestra}
        return await run_tool("get_digest", params, lambda ctx: _get_digest(ctx, symbols, finestra))
