"""The «Lavori notturni» report: the night jobs with how the night went, and the night strategies."""

import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.nightjobs.jobs import NON_PREVISTO, Ctx, job_rows
from smtrading.nightjobs.plan import night_of
from smtrading.nightjobs.routines import routine_rows
from smtrading.nightjobs.strategies import night_strategies

log = logging.getLogger(__name__)

_FAR = datetime.max.replace(tzinfo=UTC)
_WHO = {"programma": 0, "agente": 1, "PC": 2}


def _order(r: dict[str, Any]) -> tuple:
    first = r["previsto"][0]["inizio"] if r["previsto"] else r["prossimo_avvio"] or _FAR
    return (r["continuo"], _WHO.get(r["chi"], 3) if r["continuo"] else 0, first, r["nome"])


async def lavori_notturni(session: AsyncSession, redis, now: datetime, settings=None
                          ) -> dict[str, Any]:
    night = night_of(now)
    ctx = Ctx(session, redis, now, night, settings)
    rows = await job_rows(ctx)
    try:
        agents, paperclip = await routine_rows(ctx)
    except Exception as e:
        await session.rollback()
        log.warning("lavori notturni: routines not readable", exc_info=True)
        agents, paperclip = [], {"letto_alle": None, "errore": f"cicli non leggibili: {type(e).__name__}"}
    cycles = [f"{r['nome']} {r['orario']}" for r in sorted(agents, key=lambda r: r["orario"])
              if not (r["esito"] == NON_PREVISTO and r["motivo"] == "routine in pausa su Paperclip")]
    return {
        "ora": now,
        "notte": {"inizio": night.start, "fine": night.end,
                  "in_corso": night.start <= now < night.end},
        "lavori": sorted(rows + agents, key=_order),
        "paperclip": paperclip,
        "strategie": await night_strategies(session, now, cycles),
    }
