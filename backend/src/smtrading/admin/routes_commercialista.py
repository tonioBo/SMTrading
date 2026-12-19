"""Admin API of «Commercialista» (`smtrading.commercialista`): the tax dossier of every real account, admins only, each
admin every dossier (Matteo 19/12/2026); portal only, never MCP.

    GET  /api/commercialista -> {promemoria, conti: [{id, nome, broker, intestatario, anni: [2026, …] newest first}]}
    GET  /api/commercialista/{portfolio_id}/{anno} -> the dossier (`_json`)
    POST /api/commercialista/{portfolio_id}/{anno}/{tipo} (pdf | xlsx) -> the file, made now and never stored; a POST so
         that the activity log records it («commercialista.download»: account, year and kind, never an amount or a name)

Computed here in the API process, in a thread: nothing runs in the worker that keeps the stops. The only write is the
ECB's rates in `app_settings`. An error says only its type, in the log and to the user."""

import asyncio
import logging
from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Response

from smtrading.admin.auth import DbSession, require_admin
from smtrading.commercialista import cambi, dati, excel, pdf
from smtrading.commercialista.motore import Fascicolo, calcola, fine_dati, ultimo_anno
from smtrading.commercialista.regole import DOMANDE, modello
from smtrading.commercialista.riquadri import (
    PROMEMORIA,
    quadratura,
    riquadri,
    testo_modelli,
    voci_brevi,
)
from smtrading.common.config import get_settings
from smtrading.common.errors import ErrorCode, SMTError

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/commercialista", tags=["commercialista"], dependencies=[Depends(require_admin)])

TIPI = {"pdf": (pdf.crea, "application/pdf"),
        "xlsx": (excel.crea, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}
PRIVATO = {"Cache-Control": "no-store"}


def _oggi() -> date:
    return datetime.now(ZoneInfo(get_settings().tz)).date()


def _anni(primo: int | None, oggi: date) -> list[int]:
    """Gli anni di cui c'è almeno un giorno finito: il 1° gennaio l'anno nuovo non c'è ancora."""
    ultimo = ultimo_anno(oggi)
    return list(range(ultimo, min(primo or ultimo, ultimo) - 1, -1))


async def _fascicolo(session: DbSession, portfolio_id: UUID, anno: int) -> Fascicolo:
    oggi = _oggi()
    conto = next(((p, b) for p, b in await dati.conti(session) if p.id == portfolio_id), None)
    if conto is None or anno not in _anni(await dati.primo_anno(session, portfolio_id), oggi):
        raise SMTError(ErrorCode.NOT_FOUND, "fascicolo non trovato", {"field": "anno"})
    try:
        registro = await dati.raccogli(session, *conto, [fine_dati(anno, oggi), date(anno - 1, 12, 31)])
        dal = min((o.giorno for o in registro.operazioni), default=date(anno, 1, 1))
        valori = await cambi.carica(session, dal, oggi)
        await session.commit()
        return await asyncio.to_thread(calcola, registro, valori, anno, oggi)
    except Exception as e:  # noqa: BLE001 — whatever it is, its text may hold amounts
        raise _guasto(e) from None


def _guasto(e: Exception) -> SMTError:
    """Mai il testo dell'errore: potrebbe contenere importi o nomi."""
    log.error("commercialista: fascicolo non calcolato (%s)", type(e).__name__)
    return SMTError(ErrorCode.PROVIDER_UNAVAILABLE, "fascicolo non calcolato: riprova fra poco")


def _json(f: Fascicolo) -> dict[str, Any]:
    m = modello(f.anno)
    return {
        "anno": f.anno, "broker": f.registro.broker, "intestatario": f.registro.persona, "fine": f.fine.isoformat(),
        "parziale": f.parziale, "bloccato": f.bloccato,
        "quadra": next(c.esito for c in f.controlli if c.nome == "Cassa") == "ok",
        "modelli": {"anno": m.anno_modello, "da_ricontrollare": m.da_ricontrollare, "testo": testo_modelli(f)},
        "in_breve": [{"voce": a, "importo": b, "nota": c} for a, b, c in voci_brevi(f)],
        "mancano": f.mancano, "avvisi": f.avvisi,
        "controlli": [{"nome": c.nome, "esito": c.esito, "testo": c.testo} for c in f.controlli],
        "riquadri": [{"modello": x.modello, "rigo": x.rigo, "colonna": x.colonna, "cosa": x.cosa, "valore": str(x.valore),
                      "nota": x.nota} for x in riquadri(f)],
        "quadratura": [{"voce": a, "importo": b, "nota": c} for a, b, c in quadratura(f)],
        "domande": [{"testo": d.testo, "regola": d.regola} for d in DOMANDE],
        "regole": [{"regola": a, "fonte": b} for a, b in m.regole],
    }


@router.get("")
async def list_accounts(session: DbSession, response: Response) -> dict:
    response.headers.update(PRIVATO)
    oggi = _oggi()
    return {"promemoria": PROMEMORIA, "conti": [
        {"id": str(p.id), "nome": p.name, "broker": dati.BROKER[b.kind], "intestatario": dati.persona_di(b.name),
         "anni": _anni(await dati.primo_anno(session, p.id), oggi)} for p, b in await dati.conti(session)]}


@router.get("/{portfolio_id}/{anno}")
async def dossier(portfolio_id: UUID, anno: int, session: DbSession, response: Response) -> dict:
    response.headers.update(PRIVATO)
    return _json(await _fascicolo(session, portfolio_id, anno))


@router.post("/{portfolio_id}/{anno}/{tipo}")
async def download(portfolio_id: UUID, anno: int, tipo: Literal["pdf", "xlsx"], session: DbSession) -> Response:
    f = await _fascicolo(session, portfolio_id, anno)
    crea, media = TIPI[tipo]
    try:
        contenuto = await asyncio.to_thread(crea, f)
    except Exception as e:  # noqa: BLE001 — whatever it is, its text may hold amounts
        raise _guasto(e) from None
    return Response(contenuto, media_type=media, headers={
        "Content-Disposition": f'attachment; filename="{pdf.nome_file(f, tipo)}"', **PRIVATO})
