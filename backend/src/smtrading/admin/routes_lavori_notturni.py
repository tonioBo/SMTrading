"""«Lavori notturni»: read only, for every portal user (admin and viewer), never MCP.

    GET /api/lavori-notturni   {ora, notte {inizio, fine, in_corso}, lavori, paperclip, strategie}
        lavori: one row per night job (`nightjobs.jobs.row`): {id, nome, chi (programma | agente |
            PC), agente, orario, cosa, traccia, continuo, previsto [{inizio, fine}] of this night,
            prossimo_avvio, esito (ok | in_corso | in_attesa | saltato | errore | non_previsto |
            nessuna_traccia), motivo, inizio, fine, durata_s, quantita}; the night is the latest
            one that started (22:00 → 08:00 Rome);
        paperclip: {letto_alle, errore} of the reader's copy the agents' rows come from;
        strategie: {globali, gruppi} (`nightjobs.strategies.night_strategies`): what trades at
            night and its limits as configured.
"""

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends

from smtrading.admin.auth import DbSession, RedisClient, require_access
from smtrading.common.config import get_settings
from smtrading.mcp.dto import to_jsonable
from smtrading.nightjobs.service import lavori_notturni

router = APIRouter(prefix="/api", tags=["lavori-notturni"], dependencies=[Depends(require_access)])


@router.get("/lavori-notturni")
async def get_lavori_notturni(session: DbSession, redis: RedisClient) -> dict[str, Any]:
    return to_jsonable(await lavori_notturni(session, redis, datetime.now(UTC), get_settings()))
