"""Admin API of the page «Sensori del PC» (Matteo 11/12): the Windows host's hardware sensors as the worker job
«sensori pc» last read them (`smtrading.sensoripc`). Read only, for every portal user (viewer included); portal only,
never MCP. Nothing here calls the PC.

    GET /api/sensori-pc  -> sensoripc.servizio.vista (the last reading in cards, the verdict, 24 hours of the key
                            sensors)
"""

from datetime import UTC, datetime

from fastapi import APIRouter, Depends

from smtrading.admin.auth import DbSession, require_access
from smtrading.sensoripc import servizio

router = APIRouter(prefix="/api/sensori-pc", tags=["sensori-pc"], dependencies=[Depends(require_access)])


@router.get("")
async def get_sensori(session: DbSession) -> dict:
    return await servizio.vista(session, datetime.now(UTC))
