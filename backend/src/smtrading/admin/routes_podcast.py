"""Admin API of the daily podcast (smtrading.podcast, owner 09/12), shown on «Elaborazioni GPU». Reads for every portal
user (viewer included), the generation on demand admin only; portal only, never MCP. Read only on the accounts.

    GET  /api/podcast
        {edizioni: [{codice, nome, bandiera, ora, limite}], voce: {raggiungibile, motore, voce, motori: [{motore,
         voce}]} (the voice service's /salute: the engines installed; one today, Kokoro if_sara, nothing to choose),
         in_corso: edizione | null}
    GET  /api/podcast/episodi?limit
        {items: [{id, edizione, giorno, stato: pronto | inviato | errore, titolo, sommario, copione: [{tipo, testo}],
                  narrazione: {parti, mancanti}, durata_s, segmenti_s, audio_bytes, errore, origine, created_at}],
         in_corso: edizione | null}  (newest first, without the audio)
    GET  /api/podcast/episodi/{id}/audio -> audio/mpeg (404 without audio)
    POST /api/podcast/{edizione}/genera {invia: bool = false, modello: bool = true} -> 202 {avviato: edizione}
        generates an episode now in the background (a few minutes: the episode appears in the list); `invia` also
        queues it on Telegram (never claimed in job_runs: the scheduled edition still goes out); `modello` false:
        templates only. 409 while another generation runs. Audited («admin:podcast»)."""

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any

import httpx
from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, StrictBool
from sqlalchemy import select

from smtrading.admin.auth import CurrentUser, DbSession, RedisClient, require_access, require_admin
from smtrading.admin.common import _invalid
from smtrading.agents.service import write_audit
from smtrading.common.config import get_settings
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.podcast.edizioni import EDIZIONI
from smtrading.podcast.models import PodcastEpisode
from smtrading.podcast.servizio import genera

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/podcast", tags=["podcast"], dependencies=[Depends(require_access)])

MAX_LIMIT = 50
_running: dict[str, asyncio.Task] = {}


class GeneraIn(BaseModel):
    invia: StrictBool = False
    modello: StrictBool = True


def _iso(t: datetime | None) -> str | None:
    return t.isoformat() if t else None


def _item(e: PodcastEpisode) -> dict[str, Any]:
    return {"id": e.id, "edizione": e.edizione, "giorno": e.giorno.isoformat(), "stato": e.stato,
            "titolo": e.titolo, "sommario": e.sommario, "copione": e.copione, "narrazione": e.narrazione,
            "durata_s": float(e.durata_s) if e.durata_s is not None else None, "segmenti_s": e.segmenti_s,
            "audio_bytes": e.audio_bytes, "errore": e.errore, "origine": e.origine,
            "created_at": _iso(e.created_at)}


def _in_corso() -> str | None:
    return next((k for k, t in _running.items() if not t.done()), None)


@router.get("")
async def podcast_state() -> dict:
    voce: dict[str, Any] = {"raggiungibile": False, "motore": None, "voce": None, "motori": []}
    try:
        async with httpx.AsyncClient() as http:
            r = await http.get(f"{get_settings().voce_url.rstrip('/')}/salute", timeout=httpx.Timeout(4.0))
        if r.status_code == 200:
            body = r.json()
            body = body if isinstance(body, dict) else {}
            motori = body.get("motori") if isinstance(body.get("motori"), list) else []
            voce = {"raggiungibile": True, "motore": body.get("motore"), "voce": body.get("voce"), "motori": motori}
    except (httpx.HTTPError, ValueError):
        pass
    return {"edizioni": [{"codice": e.codice, "nome": e.nome, "bandiera": e.bandiera, "ora": e.ora.strftime("%H:%M"),
                          "limite": e.limite.strftime("%H:%M")} for e in EDIZIONI.values()],
            "voce": voce, "in_corso": _in_corso()}


@router.get("/episodi")
async def list_episodes(session: DbSession, limit: int = Query(10, ge=1, le=MAX_LIMIT)) -> dict:
    rows = (await session.scalars(
        select(PodcastEpisode).order_by(PodcastEpisode.created_at.desc(), PodcastEpisode.id.desc()).limit(limit))).all()
    return {"items": [_item(e) for e in rows], "in_corso": _in_corso()}


@router.get("/episodi/{episode_id}/audio")
async def episode_audio(episode_id: int, session: DbSession) -> Response:
    row = (await session.execute(select(PodcastEpisode.audio, PodcastEpisode.edizione, PodcastEpisode.giorno)
                                 .where(PodcastEpisode.id == episode_id))).first()
    if row is None or not row[0]:
        raise SMTError(ErrorCode.NOT_FOUND, "episodio senza audio", {"field": "id"})
    name = f"smtrading-{row[1]}-{row[2].isoformat()}.mp3"
    return Response(row[0], media_type="audio/mpeg",
                    headers={"Content-Disposition": f'inline; filename="{name}"', "Cache-Control": "private, max-age=3600"})


@router.post("/{edizione}/genera", status_code=202, dependencies=[Depends(require_admin)])
async def generate(edizione: str, body: GeneraIn, request: Request, user: CurrentUser, session: DbSession,
                   redis: RedisClient) -> dict:
    ed = EDIZIONI.get(edizione)
    if ed is None:
        raise _invalid("edizione", "edizione sconosciuta: ita o usa")
    if _in_corso() is not None:
        raise SMTError(ErrorCode.VERSION_CONFLICT, "un episodio è già in preparazione", {"field": "edizione"})
    await write_audit(session, agent_id=None, method="admin:podcast",
                      params={"by": user.email, "edizione": edizione, "invia": body.invia, "modello": body.modello},
                      outcome="ok", latency_ms=0)
    await session.commit()
    sm = request.app.state.sessionmaker
    runtime = getattr(request.app.state, "mcp_runtime", None)
    qs = getattr(runtime, "router", None)

    async def run() -> None:
        try:
            async with httpx.AsyncClient() as http:
                await genera(sm, redis, qs, http, ed, datetime.now(UTC), invia=body.invia, origine="richiesta",
                             usa_modello=body.modello)
        except Exception:
            log.warning("podcast: on-demand %s failed", edizione, exc_info=True)

    _running[edizione] = asyncio.create_task(run())
    return {"avviato": edizione}
