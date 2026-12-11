"""get_earnings_brief: the «prima dei conti» cards prepared by the local model (smtrading.primadeiconti), read only.

The evening before a title held (or with a resting entry order) on a real-money portfolio, or in an agent's watchlist,
reports its results, the worker job prepares one card per symbol: date and hour, consensus, last surprises, recent news
and documents, the main risks (the model never sees a portfolio). This tool reads the stored cards (no model or
provider call) and adds, now, the positions with stop and target distance of the agent's own portfolios only, its
entry orders and its watchlists; a card with none of these is not shown (owner decision of 11/12)."""

from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult

from smtrading.mcp.runtime import ToolCtx, run_tool
from smtrading.mcp.tools_market import _str
from smtrading.primadeiconti.job import per_agente


async def _get_earnings_brief(ctx: ToolCtx, symbol: Any) -> dict:
    sym = _str(symbol, "symbol").upper() if symbol not in (None, "") else None
    return await per_agente(ctx.session, ctx.agent_id, sym, redis=ctx.redis)


def register(mcp: MCPServer) -> None:
    @mcp.tool(structured_output=False)
    async def get_earnings_brief(symbol: str | None = None) -> CallToolResult:
        """The «prima dei conti» cards: prepared by the local model the evening before a title held (or with an
        open entry order) on a real-money portfolio, or in a watchlist, reports its results, kept 4 days after the
        report. Read only.
        Result: {schede: [{symbol, nome, data_conti, ora, consenso: {eps_stimato, ricavi_stimati} | null, sorprese:
        [{data, eps_stimato, eps_effettivo, sorpresa_pct}], notizie: [{titolo, data, tipo, direzione, grave, motivo,
        link}], documenti: [{titolo, data, tipo, sintesi, link}], posizioni: [{portfolio_id, portafoglio, qty,
        prezzo_medio, prezzo, risultato_pct, stop, distanza_stop_pct, obiettivo, distanza_obiettivo_pct}],
        osservazione: [{portfolio_id, portafoglio, motivo}], liste: [{lista}], sintesi: {notizie, documenti, rischi:
        [..]} | null, sintesi_esito, modello, preparata_at, testo}], stato: {esito, at, …}, nota}. Only your
        portfolios (positions and stops computed at the call) and your watchlists; `symbol` filters one title.
        Numbers come from SMTrading's sources and are checked; the summary is a small model's opinion to verify.
        Information, never an order signal."""
        return await run_tool("get_earnings_brief", {"symbol": symbol},
                              lambda ctx: _get_earnings_brief(ctx, symbol))
