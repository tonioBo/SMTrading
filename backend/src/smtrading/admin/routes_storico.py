"""Admin API of «Storico dei prezzi» (smtrading.storico). Admin only, portal only, never MCP.

    GET /api/storico-prezzi/stato        space of the three tables, rows today, backfill per kind, evening refresh,
                                         the kept data (`dati`: news, macro, sentiment, predictions, events),
                                         writers per process, the job's last pass («Salute del sistema»)
    GET /api/storico-prezzi/neurograph   {on, tipi, tipi_ammessi, chiave, stato}: the «storico» send to Sestante
    PUT /api/storico-prezzi/neurograph   {on?, tipi?} -> as GET (stored in app_settings)
"""

from fastapi import APIRouter, Depends

from smtrading.admin.auth import CurrentUser, DbSession, RedisClient, require_admin
from smtrading.admin.common import _transaction
from smtrading.admin.schemas import NeurographStoricoIn
from smtrading.agents.service import write_audit
from smtrading.common.config import get_settings
from smtrading.neurograph.sender import _key
from smtrading.storico import neurograph
from smtrading.storico.status import storico_status

router = APIRouter(prefix="/api/storico-prezzi", tags=["storico"], dependencies=[Depends(require_admin)])


@router.get("/stato")
async def stato(session: DbSession, redis: RedisClient) -> dict:
    return await storico_status(session, redis)


async def _dto(session, redis) -> dict:
    value = await neurograph.load_setting(session)
    return {**value, "tipi_ammessi": list(neurograph.TIPI), "chiave": _key(get_settings()) is not None,
            "stato": await neurograph.status(session, redis)}


@router.get("/neurograph")
async def get_neurograph(session: DbSession, redis: RedisClient) -> dict:
    return await _dto(session, redis)


@router.put("/neurograph")
async def put_neurograph(body: NeurographStoricoIn, user: CurrentUser, session: DbSession,
                         redis: RedisClient) -> dict:
    value = neurograph.clean_storico(body.model_dump(), await neurograph.load_setting(session))
    async with _transaction(session, redis):
        await neurograph.save_setting(session, value)
        await write_audit(session, agent_id=None, method="admin:neurograph_storico",
                          params={"by": user.email, **value}, outcome="ok", latency_ms=0)
    return await _dto(session, redis)
