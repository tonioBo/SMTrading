"""«Fonti europee» on «Elaborazioni GPU» (uso 5, spec 2026-12-11-fonti-europee-design): the use's switch, one switch
per source (all off after deploy), the owner's company feeds and the last collection and translation. Reads for every
portal user, changes admin only and audited («admin:fonti_eu»). Nothing here calls a feed or the model.

    GET /api/elaborazioni-gpu/fonti-eu
        {acceso, modello (None: «nessun modello», the translation does nothing), fonti: [{codice, nome, url, lingua,
         paese, termini, esito_termini, simbolo, acceso, ultima: {voci, nuove, errore} | None}], feed_ir: [...],
         raccolta: {at, ogni_minuti}, traduzione: {at, tradotte, errori, esito} | None, in_coda, oggi}
    PUT /api/elaborazioni-gpu/fonti-eu {fonti_eu?, fonti?: {codice: bool}, feed_ir?: [...]} -> as GET"""

from datetime import UTC, datetime, time
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends
from pydantic import BaseModel, StrictBool
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.admin.auth import CurrentUser, DbSession, RedisClient, require_access, require_admin
from smtrading.admin.common import _invalid
from smtrading.agents.service import write_audit
from smtrading.fontieu import fonti, job, traduzione
from smtrading.fontieu import settings as fs

router = APIRouter(prefix="/api/elaborazioni-gpu/fonti-eu", tags=["gpu"], dependencies=[Depends(require_access)])

ROME = ZoneInfo("Europe/Rome")


class FontiEuIn(BaseModel):
    fonti_eu: StrictBool | None = None
    fonti: dict[str, StrictBool] | None = None
    feed_ir: list[dict[str, Any]] | None = None


async def _dto(session: AsyncSession, redis: Any) -> dict[str, Any]:
    now = datetime.now(UTC)
    midnight = datetime.combine(now.astimezone(ROME).date(), time(0), tzinfo=ROME).astimezone(UTC)
    sw = await fs.load_switches(session)
    st = await fs.load_state(session)
    last = (st.get("raccolta") or {}).get("fonti") if isinstance(st.get("raccolta"), dict) else None
    last = last if isinstance(last, dict) else {}
    sources = await fs.all_sources(session)
    try:
        coda = await traduzione.queue_length(session, redis, now)
    except Exception:  # noqa: BLE001 - Redis down: the page still opens
        coda = None
    return {
        "acceso": sw[fs.MASTER], "modello": await fs.model(session),
        "fonti": [{"codice": f.codice, "nome": f.nome, "url": f.url, "lingua": f.lingua, "paese": f.paese,
                   "termini": f.termini, "esito_termini": f.esito_termini, "simbolo": f.simbolo,
                   "acceso": sw["fonti"].get(f.codice, False), "ultima": last.get(f.codice)} for f in sources],
        "feed_ir": [fonti.ir_dict(f) for f in sources if f.codice.startswith(fonti.IR_PREFIX)],
        "raccolta": {"at": st.get("ultima_raccolta_at"), "ogni_minuti": job.RACCOLTA_S // 60},
        "traduzione": st.get("traduzione") if isinstance(st.get("traduzione"), dict) else None,
        "in_coda": coda, "oggi": await traduzione.count_today(session, midnight),
    }


@router.get("")
async def get_fonti_eu(session: DbSession, redis: RedisClient) -> dict:
    return await _dto(session, redis)


@router.put("", dependencies=[Depends(require_admin)])
async def put_fonti_eu(body: FontiEuIn, user: CurrentUser, session: DbSession, redis: RedisClient) -> dict:
    if body.fonti_eu is None and body.fonti is None and body.feed_ir is None:
        raise _invalid("fonti_eu", "indica almeno un interruttore o l'elenco dei feed")
    if body.feed_ir is not None:
        try:
            await fs.save_feed_ir(session, body.feed_ir)
        except ValueError as e:
            raise _invalid("feed_ir", str(e)) from None
    try:
        await fs.save_switches(session, master=body.fonti_eu, per_source=body.fonti)
    except ValueError as e:
        raise _invalid("fonti", str(e)) from None
    params: dict[str, Any] = {"by": user.email}
    if body.fonti_eu is not None:
        params["fonti_eu"] = body.fonti_eu
    if body.fonti is not None:
        params["fonti"] = body.fonti
    if body.feed_ir is not None:
        params["feed_ir"] = [f.get("codice") for f in body.feed_ir if isinstance(f, dict)]
    await write_audit(session, agent_id=None, method="admin:fonti_eu", params=params, outcome="ok", latency_ms=0)
    await session.commit()
    return await _dto(session, redis)
