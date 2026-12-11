"""get_document_cards (uso 6, spec 2026-12-11-documenti-societari-design): the cards of the official documents (SEC
EDGAR 8-K, 10-Q, 10-K, 6-K, offering prospectuses; the European issuers' press releases where an open source exists)
that the local model read in full. Read only, from SMTrading's database (`documenti.schede.read_cards`): no source and
no model is called. Same class as the other data reads: a valid agent, no portfolio permission."""

from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.documenti.schede import read_cards
from smtrading.mcp.dto import parse_int
from smtrading.mcp.runtime import ToolCtx, run_tool
from smtrading.mcp.tools_storico_dati import _when

MAX_CARDS = 50
NOTE = ("Read in full by SMTrading's local model: the numbers of fatti_chiave were found verbatim in the document, "
        "impatto and motivo are the model's opinion, segnali_allarme come from rules (fonte regola) or from the model "
        "with a quote found in the text (fonte modello). Not an order and not advice: open the link and verify "
        "before acting. An empty list means no card yet (the job reads new documents of the real accounts' symbols "
        "only), not that nothing was filed.")


async def _cards(ctx: ToolCtx, symbol: Any, since: Any, limit: Any) -> dict:
    if not isinstance(symbol, str) or not symbol.strip():
        raise SMTError(ErrorCode.INVALID_ORDER, "symbol: un simbolo, es. \"AAPL\"", {"field": "symbol"})
    start = _when(since, "since")
    n = parse_int(limit, "limit", 1, MAX_CARDS) or 20
    sym = symbol.strip().upper()
    cards = await read_cards(ctx.session, sym, start.date() if start else None, n)
    return {"symbol": sym, "count": len(cards), "cards": cards, "note": NOTE}


def register(mcp: MCPServer) -> None:
    @mcp.tool(structured_output=False)
    async def get_document_cards(
        symbol: str, since: str | None = None, limit: int | str | None = 20,
    ) -> CallToolResult:
        """Cards of a company's official documents read in full by SMTrading's local model (SEC EDGAR 8-K, 10-Q,
        10-K, 6-K, offering prospectuses; European press releases where an open source exists), newest document
        first: tipo, data, titolo, link, 8-K items (voci), fatti_chiave [{testo, numeri}] (numbers found verbatim
        in the document), impatto positivo|negativo|neutro with a one-line motivo, segnali_allarme [{tipo:
        going_concern|restatement|diluizione|taglio_guidance, fonte: regola|modello, citazione}]. `since` a date
        (documents dated from it), `limit` 1-50 (default 20). The model's reading, not an order: verify the
        document before acting. Read only."""
        params = {"symbol": symbol, "since": since, "limit": limit}
        return await run_tool("get_document_cards", params, lambda ctx: _cards(ctx, symbol, since, limit))
