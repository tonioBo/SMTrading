"""Admin API of the lab's nightly snapshot (`lab.snapshot`): the switch of the Sestante step (off by default: it is
switched on by a person after Sestante's answer and Matteo's yes) and what the last nights collected. Admin only,
portal only, never MCP.

    GET /api/lab-istantanea   {sestante_on, titoli_sestante, strumenti, fondamentali: {giorno, righe},
                               sestante: {giorno, ok, errori, senza_barre}}
        errori: Sestante's errors only; senza_barre: rows written without a call (our history too short)
    PUT /api/lab-istantanea   {sestante_on} -> as GET; stored in app_settings (lab.snapshot.SETTINGS_KEY), audited
"""

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, StrictBool
from sqlalchemy import case, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.admin.auth import CurrentUser, DbSession, require_admin
from smtrading.agents.service import write_audit
from smtrading.lab import snapshot
from smtrading.lab.snapshot_models import FundamentalsSnapshot, SestanteSnapshot
from smtrading.risk.models import AppSetting

router = APIRouter(prefix="/api/lab-istantanea", tags=["lab"], dependencies=[Depends(require_admin)])


class LabSnapshotIn(BaseModel):
    sestante_on: StrictBool


async def _dto(session: AsyncSession) -> dict[str, Any]:
    fday = await session.scalar(select(func.max(FundamentalsSnapshot.day)))
    frows = await session.scalar(select(func.count()).where(FundamentalsSnapshot.day == fday)) if fday else 0
    sday = await session.scalar(select(func.max(SestanteSnapshot.day)))
    counts: dict[str, int] = {}
    if sday:
        short = (SestanteSnapshot.status == "errore") & SestanteSnapshot.message.startswith(snapshot.BARS_SHORT)
        kind = case((short, "senza_barre"), else_=SestanteSnapshot.status)
        rows = (await session.execute(
            select(kind, func.count()).where(SestanteSnapshot.day == sday).group_by(kind))).all()
        counts = {str(k): int(n) for k, n in rows}
    return {"sestante_on": await snapshot.load_sestante_on(session), "titoli_sestante": snapshot.SESTANTE_N,
            "strumenti": list(snapshot.TOOLS),
            "fondamentali": {"giorno": fday.isoformat() if fday else None, "righe": frows or 0},
            "sestante": {"giorno": sday.isoformat() if sday else None, "ok": counts.get("ok", 0),
                         "errori": counts.get("errore", 0), "senza_barre": counts.get("senza_barre", 0)}}


@router.get("")
async def get_snapshot(session: DbSession) -> dict:
    return await _dto(session)


@router.put("")
async def put_snapshot(body: LabSnapshotIn, user: CurrentUser, session: DbSession) -> dict:
    value = {"sestante_on": body.sestante_on}
    stmt = insert(AppSetting).values(key=snapshot.SETTINGS_KEY, value=value)
    await session.execute(stmt.on_conflict_do_update(index_elements=["key"], set_={"value": value}))
    await write_audit(session, agent_id=None, method="admin:lab_istantanea", params={"by": user.email, **value},
                      outcome="ok", latency_ms=0)
    await session.commit()
    return await _dto(session)
