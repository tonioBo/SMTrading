"""Tools of uso n. 8, the results conference calls transcribed and summarised by SMTrading's local model
(smtrading.conferencecall): get_call_summary (read only) and request_call_summary (queues a call; off until the
owner switches the agents' requests on). Neither touches orders, risk or portfolios; the model prepares, never
decides."""

from datetime import UTC, date, datetime
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.conferencecall import servizio
from smtrading.conferencecall import settings as cc
from smtrading.mcp.runtime import ToolCtx, run_tool


def _invalid(field: str, message: str) -> SMTError:
    return SMTError(ErrorCode.INVALID_ORDER, message, {"field": field})


def _opt(v: Any) -> str | None:
    return None if v is None or not str(v).strip() else str(v).strip()


async def _get_call_summary(ctx: ToolCtx, symbol: Any, period: Any) -> dict:
    try:
        return await servizio.scheda_di(ctx.session, str(symbol or ""), _opt(period))
    except servizio.RichiestaNonValida as e:
        raise _invalid("symbol", str(e)) from None


async def _request_call_summary(ctx: ToolCtx, symbol: Any, audio_url: Any, transcript_url: Any, period: Any,
                                call_date: Any) -> dict:
    if not (await cc.load_fonti(ctx.session))["richieste_agenti"]:
        raise SMTError(ErrorCode.FORBIDDEN, "agents' call requests are switched off by the owner: ask in the "
                                            "decision log instead", {"switch": "richieste_agenti"})
    day: date | None = None
    if _opt(call_date):
        try:
            day = date.fromisoformat(str(call_date).strip())
        except ValueError:
            raise _invalid("call_date", "call_date: AAAA-MM-GG") from None
    now = datetime.now(UTC)
    if await servizio.richieste_agenti_da(ctx.session, servizio.inizio_giorno(now)) >= servizio.AGENT_DAILY_MAX:
        raise SMTError(ErrorCode.RATE_LIMITED, f"at most {servizio.AGENT_DAILY_MAX} call requests a day",
                       {"limit": servizio.AGENT_DAILY_MAX})
    try:
        row, new = await servizio.richiedi(ctx.session, symbol=str(symbol or ""), fonte="agente",
                                           audio_url=_opt(audio_url), testo_url=_opt(transcript_url),
                                           periodo=_opt(period), data_call=day, richiesta_da=f"agent:{ctx.agent_id}")
    except servizio.RichiestaNonValida as e:
        raise _invalid("audio_url", str(e)) from None
    return {"id": row.id, "symbol": row.symbol, "queued": new, "status": row.stato,
            "note": "Queued for the local model (transcription and summary may take hours, and nothing happens while "
                    "the owner keeps the job off). Read it later with get_call_summary."}


def register(mcp: MCPServer) -> None:
    @mcp.tool(structured_output=False)
    async def get_call_summary(symbol: str, period: str | None = None) -> CallToolResult:
        """The newest summary card of a symbol's results conference call (or of `period`, e.g. "2026-Q3"),
        prepared by SMTrading's local model from the call's transcript. Result: {symbol, summary: null | {id, period,
        call_date, source, source_url, transcript_from (asr | testo), model, summarised_at, card: {sintesi, guidance
        [{voce, prima, ora, direzione, citazione, verificata}], numeri [{voce, valore, citazione, verificato}], tono
        {giudizio, perche}, domande_analisti [{tema, risposta_in_breve}], rischi, numeri_verificati, numeri_totali}},
        pending [{id, period, requested_at, source, transcribed}], note}. The card is in Italian. Use as facts only
        the numbers with verificato=true (their citation was found in the transcript). Context, never an order
        signal; summary null means no card yet (do not invent one)."""
        return await run_tool("get_call_summary", {"symbol": symbol, "period": period},
                              lambda ctx: _get_call_summary(ctx, symbol, period))

    @mcp.tool(structured_output=False)
    async def request_call_summary(symbol: str, audio_url: str | None = None, transcript_url: str | None = None,
                                   period: str | None = None, call_date: str | None = None) -> CallToolResult:
        """Queue a results conference call for transcription and summary by the local model: exactly one of
        audio_url (an https link to the call's audio file) or transcript_url (an https link to a transcript: HTML,
        text or PDF, e.g. an SEC 8-K exhibit). Only links published for download whose site allows automated
        download; never webcast pages that need a registration. FORBIDDEN while the owner keeps agents' requests
        off; at most 10 a day (RATE_LIMITED). Result: {id, symbol, queued (false: already queued), status, note}.
        Read the card later with get_call_summary."""
        return await run_tool("request_call_summary",
                              {"symbol": symbol, "audio_url": audio_url, "transcript_url": transcript_url,
                               "period": period, "call_date": call_date},
                              lambda ctx: _request_call_summary(ctx, symbol, audio_url, transcript_url, period,
                                                                call_date))
