"""Admin API of the monthly reports (`smtrading.resoconto`), shown on «Portafogli». Reads for every portal user (as
the «Resoconto» of a period), the preparation on demand admin only; portal only, never MCP.

    GET  /api/resoconti-mensili
        {items: [{id, mese: "2026-11", nome, parziale, fino_al, origine, sintesi, commento: {fonte, esito}, pdf_bytes,
         creato_at}], newest month first; in_corso, interruttore, modello (null: none chosen), stato: {esito, at, mese,
         errore?, manca?} (the last preparation: ok | attesa (data not there yet) | in_corso | errore; {} before the first)}
    GET  /api/resoconti-mensili/{id}/pdf -> application/pdf
    POST /api/resoconti-mensili/genera {mese: "scorso" | "corrente"} -> 202 {avviato: "2026-11"}
        In the background (the model's comment may take minutes); no Telegram message. 409 while another runs. Audited
        («admin:resoconto_mensile»)."""

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel
from sqlalchemy import select

from smtrading.admin.auth import CurrentUser, DbSession, RedisClient, require_access, require_admin
from smtrading.agents.service import write_audit
from smtrading.common.config import get_settings
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.newsllm import settings as gpu_settings
from smtrading.resoconto import servizio
from smtrading.resoconto.commento import LAVORO
from smtrading.resoconto.dati import mese, nome_mese
from smtrading.resoconto.job import SWITCH
from smtrading.resoconto.models import ResocontoMensile
from smtrading.resoconto.pdf import filename

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/resoconti-mensili", tags=["resoconti"], dependencies=[Depends(require_access)])

INTERROTTA = "interrotta da un riavvio"
_running: dict[str, asyncio.Task | None] = {}  # the month being prepared here (None: about to start)


class GeneraIn(BaseModel):
    mese: Literal["scorso", "corrente"]


def _now() -> datetime:
    return datetime.now(UTC)


def _in_corso() -> str | None:
    return next((k for k, t in _running.items() if t is None or not t.done()), None)


def _item(r: ResocontoMensile) -> dict[str, Any]:
    return {"id": r.id, "mese": f"{r.mese:%Y-%m}", "nome": nome_mese(r.mese), "parziale": r.parziale,
            "fino_al": r.fino_al.isoformat(), "origine": r.origine, "sintesi": r.sintesi,
            "commento": {"fonte": r.commento.get("fonte"), "esito": r.commento.get("esito")},
            "pdf_bytes": r.pdf_bytes, "creato_at": r.creato_at.isoformat()}


@router.get("")
async def list_reports(session: DbSession) -> dict:
    rows = (await session.scalars(select(ResocontoMensile).order_by(
        ResocontoMensile.mese.desc(), ResocontoMensile.parziale))).all()
    stato = await servizio.load_stato(session)
    if stato.get("esito") == "in_corso" and _in_corso() is None:  # written at the start, and nobody is doing it
        stato = {**stato, "esito": "errore", "errore": INTERROTTA}
    return {"items": [_item(r) for r in rows], "in_corso": _in_corso(),
            "interruttore": (await gpu_settings.load_switches(session))[SWITCH],
            "modello": await gpu_settings.job_model(session, LAVORO), "stato": stato}


@router.get("/{report_id}/pdf")
async def report_pdf(report_id: int, session: DbSession) -> Response:
    row = (await session.execute(select(ResocontoMensile.pdf, ResocontoMensile.mese, ResocontoMensile.parziale)
                                 .where(ResocontoMensile.id == report_id))).first()
    if row is None:
        raise SMTError(ErrorCode.NOT_FOUND, "resoconto non trovato", {"field": "id"})
    return Response(row[0], media_type="application/pdf", headers={
        "Content-Disposition": f'attachment; filename="{filename(row[1], row[2])}"', "Cache-Control": "no-store"})


@router.post("/genera", status_code=202, dependencies=[Depends(require_admin)])
async def generate(body: GeneraIn, request: Request, user: CurrentUser, session: DbSession, redis: RedisClient) -> dict:
    now, zone = _now(), ZoneInfo(get_settings().tz)
    m = mese(body.mese, now.astimezone(zone).date())
    if _in_corso() is not None:
        raise SMTError(ErrorCode.VERSION_CONFLICT, "un resoconto è già in preparazione", {"field": "mese"})
    qs = getattr(getattr(request.app.state, "mcp_runtime", None), "router", None)
    if qs is None:
        raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE, "prezzi non disponibili: riprova fra poco", {"field": "mese"})
    sm = request.app.state.sessionmaker

    async def run() -> None:
        try:
            pronto = await servizio.prepara(sm, redis, qs, m, now, zone)
            async with sm() as s, s.begin():
                await servizio.salva(s, pronto, "richiesta")
                await servizio.save_stato(s, "ok", now, mese=m.chiave)
        except Exception as e:
            log.warning("resoconto mensile: on-demand %s failed", m.chiave, exc_info=True)
            async with sm() as s, s.begin():
                await servizio.save_stato(s, "errore", now, mese=m.chiave, errore=type(e).__name__)

    _running.clear()
    _running[m.chiave] = None  # before any await: a second click finds it
    try:
        await servizio.save_stato(session, "in_corso", now, mese=m.chiave)
        await write_audit(session, agent_id=None, method="admin:resoconto_mensile",
                          params={"by": user.email, "mese": m.chiave, "parziale": m.parziale}, outcome="ok",
                          latency_ms=0)
        await session.commit()
        _running[m.chiave] = asyncio.create_task(run())
    except BaseException:
        _running.clear()
        raise
    return {"avviato": m.chiave}
