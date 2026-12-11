"""Admin API of uso n. 8, «conference call sui risultati» (smtrading.conferencecall; spec
2026-12-11-conference-call-design.md). Reads for every portal user, writes admin only and audited; portal only, never
MCP. Nothing here calls the PC: the job does the work.

    GET /api/conference-call
        {interruttore, modello (null: not chosen), fonti {sec_edgar, richieste_agenti}, asr {base_url, model,
         timeout_s}, stato (the job's last state), in_coda, calls: [call without the transcript] (newest 50)}
    GET /api/conference-call/{id}   -> the call with its transcript
    POST /api/conference-call {simbolo, audio_url? | testo? | testo_url?, periodo?, data_call?} -> {call, nuova}
        the owner's manual request (audit «admin:conference_call»); 400 on a bad request
    PUT /api/conference-call/impostazioni {asr_url?, asr_model?, asr_timeout_s?, sec_edgar?, richieste_agenti?}
        -> as GET (audit «admin:conference_call_impostazioni»)
The job's switch and model are on «Elaborazioni GPU» (`conference_call`)."""

from datetime import date
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, StrictBool
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.admin.auth import CurrentUser, DbSession, require_access, require_admin
from smtrading.admin.common import _invalid
from smtrading.agents.service import write_audit
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.conferencecall import servizio
from smtrading.conferencecall import settings as cc
from smtrading.conferencecall.models import ConferenceCall
from smtrading.newsllm import settings as llm

router = APIRouter(prefix="/api/conference-call", tags=["conference-call"], dependencies=[Depends(require_access)])

LIST_LIMIT = 50


class CallIn(BaseModel):
    simbolo: str = Field(max_length=32)
    audio_url: str | None = Field(None, max_length=2000)
    testo_url: str | None = Field(None, max_length=2000)
    testo: str | None = Field(None, max_length=servizio.MAX_TESTO_CHARS)
    periodo: str | None = Field(None, max_length=16)
    data_call: date | None = None


class SettingsIn(BaseModel):
    asr_url: str | None = Field(None, max_length=500)
    asr_model: str | None = Field(None, max_length=128)
    asr_timeout_s: float | None = Field(None, gt=0, le=4 * 3600)
    sec_edgar: StrictBool | None = None
    richieste_agenti: StrictBool | None = None


async def _dto(session: AsyncSession) -> dict[str, Any]:
    rows = (await session.scalars(select(ConferenceCall).order_by(ConferenceCall.id.desc()).limit(LIST_LIMIT))).all()
    return {"interruttore": (await llm.load_switches(session))[cc.SWITCH],
            "modello": (await llm.load_models(session))[cc.LAVORO],
            "fonti": await cc.load_fonti(session), "asr": await cc.load_asr_raw(session),
            "stato": await cc.load_state(session), "in_coda": await servizio.in_coda(session),
            "calls": [servizio.dto(r) for r in rows]}


@router.get("")
async def get_calls(session: DbSession) -> dict:
    return await _dto(session)


@router.get("/{call_id}")
async def get_call(call_id: int, session: DbSession) -> dict:
    r = await session.get(ConferenceCall, call_id)
    if r is None:
        raise SMTError(ErrorCode.NOT_FOUND, "call non trovata", {"id": call_id})
    return servizio.dto(r, con_testo=True)


@router.post("", dependencies=[Depends(require_admin)])
async def post_call(body: CallIn, user: CurrentUser, session: DbSession) -> dict:
    try:
        row, new = await servizio.richiedi(session, symbol=body.simbolo, fonte="manuale", audio_url=body.audio_url,
                                           testo_url=body.testo_url, testo=body.testo, periodo=body.periodo,
                                           data_call=body.data_call, richiesta_da=user.email)
    except servizio.RichiestaNonValida as e:
        raise _invalid("simbolo", str(e)) from None
    await write_audit(session, agent_id=None, method="admin:conference_call",
                      params={"by": user.email, "simbolo": row.symbol, "ingresso": row.ingresso,
                              "url": row.origine_url, "id": row.id, "nuova": new},
                      outcome="ok", latency_ms=0)
    await session.commit()
    return {"call": servizio.dto(row), "nuova": new}


@router.put("/impostazioni", dependencies=[Depends(require_admin)])
async def put_settings(body: SettingsIn, user: CurrentUser, session: DbSession) -> dict:
    given = {k: getattr(body, k) for k in body.model_fields_set}
    if not given:
        raise _invalid("impostazioni", "indica almeno un'impostazione")
    asr = {f: given[k] for k, f in (("asr_url", "base_url"), ("asr_model", "model"), ("asr_timeout_s", "timeout_s"))
           if k in given}
    src = {k: given[k] for k in cc.FONTI if k in given and given[k] is not None}
    try:
        if asr:
            await cc.save_asr(session, asr)
        if src:
            await cc.save_fonti(session, src)
    except ValueError as e:
        raise _invalid("impostazioni", str(e)) from None
    await write_audit(session, agent_id=None, method="admin:conference_call_impostazioni",
                      params={"by": user.email, **given}, outcome="ok", latency_ms=0)
    await session.commit()
    return await _dto(session)
