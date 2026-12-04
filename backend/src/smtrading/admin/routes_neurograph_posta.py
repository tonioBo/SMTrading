"""Admin API of the «Posta di Sestante» (neurograph.posta): the mailbox between the two Claude sessions and Sestante's
guide to its tools, read only, for every user (admin and viewer), portal only, never MCP. Nothing is sent from here.

    GET /api/neurograph-posta?aggiorna=false
            {raggiungibile, aggiornata, avviso, introduzione, aperti,
             messaggi: [{numero, oggetto, mittente, quando, aperta, corpo}]}  newest first
    GET /api/neurograph-posta/guida?aggiorna=false
            {raggiungibile, aggiornata, avviso, testo}

Sestante down (the VPN off): 200 with `raggiungibile` false, the «non raggiungibile» notice and the last copy with its
time (`aggiornata`), if there is one; never an error page.
"""

from fastapi import APIRouter, Depends

from smtrading.admin.auth import DbSession, RedisClient, require_access
from smtrading.neurograph import posta

router = APIRouter(prefix="/api/neurograph-posta", tags=["neurograph"], dependencies=[Depends(require_access)])


@router.get("")
async def get_posta(redis: RedisClient, session: DbSession, aggiorna: bool = False) -> dict:
    return await posta.posta(redis, session, refresh=aggiorna)


@router.get("/guida")
async def get_guida(redis: RedisClient, session: DbSession, aggiorna: bool = False) -> dict:
    return await posta.guida(redis, session, refresh=aggiorna)
