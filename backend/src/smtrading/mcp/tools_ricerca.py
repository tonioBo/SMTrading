"""The Ricerca notturna for the agents (spec 2026-12-12-ricerca-notturna-design): get_research_candidates (CEO and
Sperimentatore, read only: the candidates, the nights, the «non funziona» list) and add_research_family (Sperimentatore:
a family to try at the next nights; writes only the Ricerca's own table)."""

from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult
from sqlalchemy import select

from smtrading.agents.models import Agent
from smtrading.mcp.runtime import ToolCtx, run_tool
from smtrading.ricerca import vista


async def _get(ctx: ToolCtx, stato: Any) -> dict:
    data = await vista.panoramica(ctx.session, stato=stato or None, portale=False)
    return {k: data[k] for k in ("candidate", "in_prova", "non_funziona", "notti", "soglie")}


async def _add(ctx: ToolCtx, dati: dict) -> dict:
    name = await ctx.session.scalar(select(Agent.name).where(Agent.id == ctx.agent_id)) or str(ctx.agent_id)
    row = await vista.suggerisci(ctx.session, dati, name)
    return vista.famiglia_dto(row)


def register(mcp: MCPServer) -> None:
    @mcp.tool(structured_output=False)
    async def get_research_candidates(stato: str | None = None) -> CallToolResult:
        """Ricerca notturna di SMTrading (ogni notte 22:30-06:30 prova in massa varianti delle strategie approvate e
        combinazioni nuove sullo storico, con i controlli contro la fortuna). Restituisce {candidate: [{ref (RIC-n),
        nome, descrizione, stato (in_attesa | in_prova | proposta | ritirata | scaduta), motivo, strategia, params,
        simboli, genitore_ref (la strategia da cui nasce una messa a punto), metriche (oos = il risultato fuori
        campione, quello che conta: la procedura di scelta ripetuta in ogni finestra sul solo passato; oos_parametri =
        i parametri della candidata sulle stesse finestre, ma scelti guardando tutta la storia: ottimistico; entrambi
        con cagr_pct, sharpe, max_drawdown_pct; finestre_positive, genitore_oos, compra_tieni_oos), controlli, dsr,
        criteri (la prova dal vivo sul portafoglio nascosto: giorni, operazioni, netto, drawdown), portafoglio}] (le
        più recenti prima), in_prova, non_funziona: [{chiave, nome, motivo, quando}] (famiglie scartate negli ultimi
        30 giorni: non riproporle), notti (le ultime 14), soglie}. `stato` filtra le candidate. Una candidata in
        «proposta» ha superato 20 giorni di prova: il CEO decide da solo per i portafogli di prova (approvata RIC-n,
        oppure modificata della strategia d'origine). Sui conti reali una RIC-n, o una strategia che ne segue le
        regole, entra solo dopo il secondo periodo e col sì di Matteo nel portale, mai per decisione di un agente:
        `consenso` {stato: attesa | si | no, motivo, chiesto_at, deciso_at, importo_eur} (null: non ancora pronta) lo
        dice; senza «si» le entrate sono rifiutate (FORBIDDEN). `importo_eur` è il massimo che la strategia può avere
        aperto su tutti i conti reali insieme (posizioni e acquisti in attesa): oltre, l'entrata è rifiutata
        (RISK_LIMIT_EXCEEDED). Le uscite mai. Sola lettura."""
        return await run_tool("get_research_candidates", {"stato": stato}, lambda ctx: _get(ctx, stato))

    @mcp.tool(structured_output=False)
    async def add_research_family(strategia: str, simboli: list[str], entrata: str | None = None,
                                  uscita: str | None = None, filtro: str | None = None,
                                  nota: str | None = None) -> CallToolResult:
        """Chiede alla Ricerca notturna di provare una famiglia alle prossime notti. `strategia`: un tipo predefinito
        (rsi_reversion, sma_crossover, donchian_breakout, …) oppure «combinata» con `entrata` (rsi | bollinger |
        rottura | ribasso | ibs | momento), `uscita` (rsi | media | minimo | massimo_prec | nessuna) e `filtro`
        (nessuno | trend | volatilita). `simboli`: da 1 a 20 simboli del catalogo. `nota`: perché (al massimo 300
        caratteri). La ricerca prova la griglia dei parametri con gli stessi controlli di tutte le altre famiglie;
        al massimo 20 famiglie suggerite in attesa. Restituisce la famiglia {chiave, nome, strategia, simboli,
        suggerita_da, nota}. Scrive solo nella tabella della Ricerca: nessun ordine, nessuna strategia approvata."""
        dati = {"strategia": strategia, "simboli": simboli, "entrata": entrata, "uscita": uscita, "filtro": filtro,
                "nota": nota}
        return await run_tool("add_research_family", dati, lambda ctx: _add(ctx, dati))
