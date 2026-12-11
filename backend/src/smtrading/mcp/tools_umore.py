"""get_social_mood («umore dei social», uso 9, spec 2026-12-11-umore-social-design.md): a symbol's mood on public
social posts, day by day, as the local model read them (`smtrading.umore`). Read only, from SMTrading's own
database: no source is called, nothing is written. Same class as the other data reads (a valid agent, no portfolio
permission)."""

from datetime import UTC, datetime
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.mcp.dto import parse_int
from smtrading.mcp.runtime import ToolCtx, run_tool
from smtrading.umore import servizio

DEFAULT_DAYS = 7


async def _get_social_mood(ctx: ToolCtx, symbol: Any, days: Any) -> dict:
    if not isinstance(symbol, str) or not symbol.strip() or len(symbol.strip()) > 32:
        raise SMTError(ErrorCode.INVALID_ORDER, "symbol: un simbolo, es. AAPL o ENI.MI", {"field": "symbol"})
    n = parse_int(days, "days", 1, servizio.MAX_DAYS) or DEFAULT_DAYS
    return await servizio.mood(ctx.session, symbol.strip(), days=n, now=datetime.now(UTC))


def register(mcp: MCPServer) -> None:
    @mcp.tool(structured_output=False)
    async def get_social_mood(symbol: str, days: int | str | None = DEFAULT_DAYS) -> CallToolResult:
        """Mood of public social posts on a symbol (Bluesky, Reddit when switched on), read by SMTrading's local
        model; SMTrading's own database, no source called. {symbol, giorni: [{giorno, menzioni (spam excluded),
        tono_medio (-2..+2), voci (unconfirmed rumours / pump attempts), spam, media_30g (mentions per day in the 30
        days before), rapporto, segnali: picco_menzioni | tono_crollato | possibile_pump}], ultimi_post: [{fonte,
        ora, estratto, tono, argomento, voce}] (newest 10, no authors), fonti_accese, nota}. `days` 1-30 (default
        7), oldest first. Context only, never an order signal: a signal means «check news and price». Empty lists:
        the job is off or read nothing, not «nobody talks about it». Read only."""
        return await run_tool("get_social_mood", {"symbol": symbol, "days": days},
                              lambda ctx: _get_social_mood(ctx, symbol, days))
