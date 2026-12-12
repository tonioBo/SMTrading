"""The owner's yes for real money (owner decision 12/12/2026 23:20, `consensi.service`): a strategy of the Ricerca
notturna (RIC-n) or of the Laboratorio (LAB-n) opens positions on the real accounts only after it.

    POST /api/conti-reali/{ref}/si {totp, importo_eur}  -> the answer ({stato, si_possibile, motivo, chiesto_at,
        deciso_at, importo_eur, deciso_da}): the yes with its maximum amount in EUR (required, no default: what the
        strategy may have open on all the real portfolios together), or the new amount of an admitted one; admin only,
        with TOTP on and a valid, unused code (the guards of the real-money actions, 403 with field «totp»); 400 in Italian when the strategy is not ready, no longer approved or the amount is wrong
    POST /api/conti-reali/{ref}/no         -> as above: the no, or the yes taken back; admin only, no code (safer)

404 on an unknown ref. Audited as «admin:conti_reali.si» / «.importo» / «.no» with who. No MCP tool does this."""

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from smtrading.admin.auth import CurrentAdmin, DbSession, RedisClient, require_access
from smtrading.admin.common import _transaction
from smtrading.agents.service import write_audit
from smtrading.brokers.live.service import _require_totp_enabled, _verify_totp
from smtrading.consensi import service as consensi
from smtrading.mcp.dto import to_jsonable

router = APIRouter(prefix="/api/conti-reali", tags=["conti-reali"], dependencies=[Depends(require_access)])


class SiIn(BaseModel):
    totp: str | None = Field(None, max_length=16)
    importo_eur: str | None = Field(None, max_length=32)


async def _audit(session, what: str, ref: str, by: str, **extra) -> None:
    await write_audit(session, agent_id=None, method=f"admin:conti_reali.{what}", params={"by": by, "ref": ref, **extra},
                      outcome="ok", latency_ms=0)


@router.post("/{ref}/si")
async def post_si(ref: str, body: SiIn, admin: CurrentAdmin, session: DbSession, redis: RedisClient) -> dict[str, Any]:
    ref = ref.strip().upper()
    async with _transaction(session, redis):
        _require_totp_enabled(admin)
        importo = consensi.verifica_importo(body.importo_eur)  # before the code: a refusal does not use it up
        before = await consensi.verifica_si(session, ref)
        prima = before.riga.importo_eur if before.ammessa else None
        await _verify_totp(redis, admin, body.totp)
        st = await consensi.si(session, ref, admin.email, importo, datetime.now(UTC))
        await _audit(session, "si" if prima is None else "importo", ref, admin.email, importo_eur=str(importo),
                     prima_eur=None if prima is None else str(prima))
        out = to_jsonable(consensi.dto(st, portale=True))
    return out


@router.post("/{ref}/no")
async def post_no(ref: str, admin: CurrentAdmin, session: DbSession, redis: RedisClient) -> dict[str, Any]:
    ref = ref.strip().upper()
    async with _transaction(session, redis):
        st = await consensi.no(session, ref, admin.email, datetime.now(UTC))
        await _audit(session, "no", ref, admin.email)
        out = to_jsonable(consensi.dto(st, portale=True))
    return out or {"stato": "no", "si_possibile": False}
