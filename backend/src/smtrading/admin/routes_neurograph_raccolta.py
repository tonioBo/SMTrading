"""Admin API of «Raccolta per Neurograph» (neurograph.raccolta): the market data SMTrading already fetches, forwarded
to Neurograph continuously, in parts. Admin only, portal only, never MCP.

    GET /api/neurograph-raccolta        {on, capacita, fornitori_esclusi, capacita_ammesse, chiave}
    PUT /api/neurograph-raccolta        {on?, capacita?, fornitori_esclusi?} -> as GET
            stored in app_settings and mirrored to Redis for every process (the worker refreshes the mirror at every
            pass, so a mirror write that fails here is repaired within minutes)
    GET /api/neurograph-raccolta/stato  {righe_in_attesa, piu_vecchia, parti_oggi, byte_inviati_oggi, scartati,
                                         ultimo_invio, attiva}
"""

import logging
from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy.dialects.postgresql import insert

from smtrading.admin.auth import CurrentUser, DbSession, RedisClient, require_admin
from smtrading.admin.common import _transaction
from smtrading.admin.schemas import NeurographRaccoltaIn
from smtrading.agents.service import write_audit
from smtrading.common.config import get_settings
from smtrading.neurograph import raccolta
from smtrading.neurograph.raccolta_job import load_setting
from smtrading.neurograph.sender import _key
from smtrading.risk.models import AppSetting

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/neurograph-raccolta", tags=["neurograph"],
                   dependencies=[Depends(require_admin)])


def _dto(value: dict[str, Any]) -> dict[str, Any]:
    return {**raccolta.raccolta_dto(value), "capacita_ammesse": list(raccolta.CAPACITA),
            "chiave": _key(get_settings()) is not None}


@router.get("")
async def get_raccolta(session: DbSession) -> dict:
    return _dto(await load_setting(session))


@router.put("")
async def put_raccolta(body: NeurographRaccoltaIn, user: CurrentUser, session: DbSession,
                       redis: RedisClient) -> dict:
    value = raccolta.clean_raccolta(body.model_dump(), await load_setting(session))
    async with _transaction(session, redis):
        stmt = insert(AppSetting).values(key=raccolta.SETTINGS_KEY, value=value)
        await session.execute(stmt.on_conflict_do_update(index_elements=["key"],
                                                         set_={"value": value}))
        await write_audit(session, agent_id=None, method="admin:neurograph_raccolta",
                          params={"by": user.email, **value}, outcome="ok", latency_ms=0)
    try:
        await raccolta.publish_mirror(redis, value, _key(get_settings()) is not None)
    except Exception:  # the worker's next pass writes it
        log.warning("raccolta: setting mirror not written", exc_info=True)
    return _dto(value)


@router.get("/stato")
async def stato(redis: RedisClient) -> dict:
    return await raccolta.status(redis)
