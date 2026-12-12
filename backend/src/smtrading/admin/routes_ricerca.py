"""Portal API of the «Ricerca notturna» (spec 2026-12-12-ricerca-notturna-design).

    GET /api/ricerca[?stato=]  -> {notti, candidate, attesa, in_prova, non_funziona, suggerite, soglie} (every user)
    POST /api/ricerca/famiglie {strategia, simboli, entrata?, uscita?, filtro?, nota?} -> the family (admin only,
        audit «admin:ricerca_famiglia»); 400 on a bad request"""

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from smtrading.admin.auth import CurrentUser, DbSession, require_access, require_admin
from smtrading.agents.service import write_audit
from smtrading.ricerca import vista

router = APIRouter(prefix="/api/ricerca", tags=["ricerca"], dependencies=[Depends(require_access)])


class FamigliaIn(BaseModel):
    strategia: str = Field(max_length=64)
    simboli: list[str] = Field(max_length=vista.MAX_SIMBOLI)
    entrata: str | None = Field(None, max_length=32)
    uscita: str | None = Field(None, max_length=32)
    filtro: str | None = Field(None, max_length=32)
    nota: str | None = Field(None, max_length=vista.MAX_NOTA)


@router.get("")
async def get_ricerca(session: DbSession, stato: str | None = None) -> dict[str, Any]:
    return await vista.panoramica(session, stato=stato)  # a bad stato: INVALID_ORDER, 400


@router.post("/famiglie", dependencies=[Depends(require_admin)])
async def post_famiglia(body: FamigliaIn, user: CurrentUser, session: DbSession) -> dict[str, Any]:
    row = await vista.suggerisci(session, body.model_dump(), user.email)  # INVALID_ORDER: 400
    await write_audit(session, agent_id=None, method="admin:ricerca_famiglia",
                      params={"by": user.email, **body.model_dump(), "chiave": row.chiave},
                      outcome="ok", latency_ms=0)
    await session.commit()
    return vista.famiglia_dto(row)
