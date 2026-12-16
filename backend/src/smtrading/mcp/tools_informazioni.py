"""The read-only tools of the five pieces of information of 16/12 (`smtrading.informazioni`): get_central_banks (Fed
and ECB documents read by the local model), get_insider_trades (SEC Form 4 read by code), get_company_links
(suppliers, customers, competitors and the grave news on them). The macro releases against the consensus are in
get_economic_calendar, the unconfirmed rumours in the news tools' `classificazione`. Only SMTrading's database: no
source and no model is called. Same class as the other data reads (a valid agent, no portfolio permission)."""

from datetime import UTC, datetime
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.informazioni import servizio
from smtrading.mcp.dto import parse_int
from smtrading.mcp.runtime import ToolCtx, run_tool

DEFAULT_DAYS_BANCHE = 14
DEFAULT_DAYS_INSIDER = 90
BANCHE = {"fed": "fed", "bce": "bce", "ecb": "bce"}


def _symbol(v: Any, *, required: bool = True) -> str | None:
    if v is None and not required:
        return None
    if not isinstance(v, str) or not v.strip() or len(v.strip()) > 32:
        raise SMTError(ErrorCode.INVALID_ORDER, "symbol: un simbolo, es. AAPL", {"field": "symbol"})
    return v.strip().upper()


async def _central_banks(ctx: ToolCtx, days: Any, bank: Any) -> dict:
    n = parse_int(days, "days", 1, servizio.MAX_DAYS_BANCHE) or DEFAULT_DAYS_BANCHE
    banca = None
    if bank is not None:
        banca = BANCHE.get(str(bank).strip().lower())
        if banca is None:
            raise SMTError(ErrorCode.INVALID_ORDER, "bank: \"fed\" o \"bce\"", {"field": "bank"})
    return await servizio.note_banche(ctx.session, days=n, banca=banca, now=datetime.now(UTC))


async def _insider(ctx: ToolCtx, symbol: Any, days: Any) -> dict:
    sym = _symbol(symbol)
    n = parse_int(days, "days", 1, servizio.MAX_DAYS_INSIDER) or DEFAULT_DAYS_INSIDER
    return await servizio.operazioni_insider(ctx.session, sym, days=n, now=datetime.now(UTC))  # type: ignore[arg-type]


async def _links(ctx: ToolCtx, symbol: Any) -> dict:
    return await servizio.legami_di(ctx.session, _symbol(symbol, required=False), datetime.now(UTC))


def register(mcp: MCPServer) -> None:
    @mcp.tool(structured_output=False)
    async def get_central_banks(days: int | str | None = DEFAULT_DAYS_BANCHE,
                                bank: str | None = None) -> CallToolResult:
        """Fed and ECB documents (monetary policy statements, press conferences, speeches, interviews, testimonies,
        accounts) read by SMTrading's local model, newest first: {documenti: [{banca fed|bce, tipo, titolo, data,
        tono falco|colomba|neutro, decisione rialzo|taglio|invariati (only when the document announces one),
        cosa_cambia (Italian: what changes for the markets), novita (what changed against the bank's previous
        document), link}], nota}. `days` 1-30 (default 14), `bank` "fed" or "bce" (default both). The model's
        reading, never an order signal: open the link when it matters. Read only."""
        return await run_tool("get_central_banks", {"days": days, "bank": bank},
                              lambda ctx: _central_banks(ctx, days, bank))

    @mcp.tool(structured_output=False)
    async def get_insider_trades(symbol: str, days: int | str | None = DEFAULT_DAYS_INSIDER) -> CallToolResult:
        """Insider dealing of a US company (SEC Form 4, read by code: exact numbers): {symbol, riepilogo:
        {acquisti_mercato, vendite_mercato, vendite_piano_10b5_1: {operazioni, azioni, valore_usd}}, operazioni:
        [{data, persona, ruolo, codice (P purchase, S sale, A grant, M exercise, F tax, G gift…), operazione,
        azioni, prezzo, azioni_dopo, piano_10b5_1, depositato, link}] newest first, nota}. `days` 1-365 (default
        90). Only the titles SMTrading holds or watches are read; an empty list means none filed (or the title is
        not followed / not US). Information, never an order. Read only."""
        return await run_tool("get_insider_trades", {"symbol": symbol, "days": days},
                              lambda ctx: _insider(ctx, symbol, days))

    @mcp.tool(structured_output=False)
    async def get_company_links(symbol: str | None = None) -> CallToolResult:
        """Suppliers, customers and competitors of a company and the grave news on them. With `symbol`: {symbol,
        dal_bilancio: {fornitori, clienti, concorrenti: [{nome, ticker|null}], documento, letto_at, esito} (latest
        annual report, read by the local model; US titles held), dalle_notizie: [{legato, relazione, volte}] (from
        the classified news of the last 90 days), notizie_gravi_legati: [{simbolo, legato, relazione, notizia}]
        (last 7 days), nota}. Without `symbol`: the grave news of the last 7 days on companies linked to every title
        held. Information to verify, never an order. Read only."""
        return await run_tool("get_company_links", {"symbol": symbol}, lambda ctx: _links(ctx, symbol))
