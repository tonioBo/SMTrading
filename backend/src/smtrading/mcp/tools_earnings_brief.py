"""get_earnings_brief: the «prima dei conti» cards prepared by the local model (smtrading.primadeiconti), read only.

The evening before a title held (or with a resting entry order) on a real-money portfolio reports its results, the
worker job prepares a card: date and hour, consensus, last surprises, recent news and documents, stop and target
distance per portfolio, the main risks. This tool only reads the stored cards (no model or provider call); the
portfolios the agent cannot access are taken out of each card, a card left with none is not shown."""

from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult

from smtrading.mcp.runtime import ToolCtx, run_tool
from smtrading.mcp.tools_market import _str
from smtrading.primadeiconti.job import per_agente


async def _get_earnings_brief(ctx: ToolCtx, symbol: Any) -> dict:
    sym = _str(symbol, "symbol").upper() if symbol not in (None, "") else None
    return await per_agente(ctx.session, ctx.agent_id, sym)


def register(mcp: MCPServer) -> None:
    @mcp.tool(structured_output=False)
    async def get_earnings_brief(symbol: str | None = None) -> CallToolResult:
        """The «prima dei conti» cards: prepared by the local model the evening before a title held (or with an
        open entry order) on a real-money portfolio reports its results, kept 4 days after the report. Read only.
        Result: {schede: [{symbol, nome, data_conti, ora, consenso: {eps_stimato, ricavi_stimati} | null, sorprese:
        [{data, eps_stimato, eps_effettivo, sorpresa_pct}], notizie: [{titolo, data, tipo, direzione, grave, motivo,
        link}], documenti: [{titolo, data, tipo, sintesi, link}], posizioni: [{portfolio_id, portafoglio, qty,
        prezzo_medio, prezzo, risultato_pct, stop, distanza_stop_pct, obiettivo, distanza_obiettivo_pct}],
        osservazione: [{portfolio_id, portafoglio, motivo}], sintesi: {notizie, documenti, rischi: [..]} | null,
        sintesi_esito, modello, preparata_at, testo}], stato: {esito, at, …}, nota}. Only your portfolios; `symbol`
        filters one title. Numbers come from SMTrading's sources and are checked; the summary is a small model's
        opinion to verify. Information, never an order signal."""
        return await run_tool("get_earnings_brief", {"symbol": symbol},
                              lambda ctx: _get_earnings_brief(ctx, symbol))
