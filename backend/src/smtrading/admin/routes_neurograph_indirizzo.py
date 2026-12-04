"""Admin API of the «Indirizzo di Sestante» (neurograph.indirizzo): every connection detail of Sestante, edited from the
«Sestante» page. Admin only, audited, portal only, never MCP. The export key is never shown nor edited here.

    GET  /api/neurograph-indirizzo
            {origine: portale|server, valori, predefiniti, url: {serie, dati, posta, guida} (from valori),
             attivi: {serie, dati, posta, guida} (the URLs in use; null = off or not configured),
             chiave_impostata, nota_chiave}
    PUT  /api/neurograph-indirizzo        {every field of valori} -> as GET
            validated (scheme http|https, host an IP or a name, port 1–65535, paths from «/», no credentials,
            timeouts, switches), stored in app_settings; in force at once here, within a minute elsewhere
    POST /api/neurograph-indirizzo/prova  {every field of valori} | {} (the values in force)
            {risultati: [{uso, url, ok, esito}]}: GET on the mailbox and the guide, HEAD on the tools' and the nightly
            push's paths (never a POST: nothing is sent); any HTTP answer from those two means the host answers
"""

import asyncio
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Body, Depends
from sqlalchemy.dialects.postgresql import insert

from smtrading.admin.auth import CurrentUser, DbSession, RedisClient, require_admin
from smtrading.admin.common import _transaction
from smtrading.agents.service import write_audit
from smtrading.common.config import get_settings
from smtrading.flow import pulses
from smtrading.neurograph import indirizzo, posta
from smtrading.neurograph.sender import _key
from smtrading.risk.models import AppSetting

Valori = Annotated[dict[str, Any], Body()]
router = APIRouter(prefix="/api/neurograph-indirizzo", tags=["neurograph"], dependencies=[Depends(require_admin)])

PROVA_TIMEOUT_S = 10.0
USI = {"serie": "Strumenti degli agenti", "dati": "Invio notturno", "posta": "Posta", "guida": "Guida"}


def _dto(ng: indirizzo.Indirizzi) -> dict[str, Any]:
    return {"origine": ng.origine, "valori": ng.valori, "predefiniti": indirizzo.DEFAULTS,
            "url": indirizzo.urls(ng.valori),
            "attivi": {"serie": ng.serie, "dati": ng.dati, "posta": ng.posta, "guida": ng.guida},
            "chiave_impostata": _key(get_settings()) is not None, "nota_chiave": indirizzo.KEY_NOTE}


@router.get("")
async def get_indirizzo(session: DbSession) -> dict:
    indirizzo.reset_cache()  # the page shows what is stored now
    return _dto(await indirizzo.risolvi(session))


@router.put("")
async def put_indirizzo(user: CurrentUser, session: DbSession, redis: RedisClient,
                        body: Valori) -> dict:
    value = indirizzo.pulisci(body)
    async with _transaction(session, redis):
        stmt = insert(AppSetting).values(key=indirizzo.SETTINGS_KEY, value=value)
        await session.execute(stmt.on_conflict_do_update(index_elements=["key"], set_={"value": value}))
        await write_audit(session, agent_id=None, method="admin:neurograph_indirizzo",
                          params={"by": user.email, **value}, outcome="ok", latency_ms=0)
    indirizzo.reset_cache()
    await posta.forget(redis)
    return _dto(await indirizzo.risolvi(session))


async def _prova(client: httpx.AsyncClient, uso: str, url: str) -> dict[str, Any]:
    head = uso in ("serie", "dati")
    try:
        r = await (client.head(url) if head else client.get(url))
    except httpx.HTTPError as exc:
        return {"uso": uso, "url": url, "ok": False, "esito": f"nessuna risposta ({type(exc).__name__})"}
    ok = r.status_code < 500 if head else r.status_code == 200
    esito = f"risponde (HTTP {r.status_code})" if ok else f"errore (HTTP {r.status_code})"
    return {"uso": uso, "url": url, "ok": ok, "esito": esito}


@router.post("/prova")
async def prova(session: DbSession, redis: RedisClient, body: Valori) -> dict:
    valori = indirizzo.pulisci(body) if body else (await indirizzo.risolvi(session)).valori
    urls = indirizzo.urls(valori)
    timeout = min(PROVA_TIMEOUT_S, float(valori["timeout_posta_s"]))
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
        out = await asyncio.gather(*(_prova(client, uso, urls[uso]) for uso in USI))
    await pulses.add(redis, pulses.NG_POSTA, "prova", ok=all(r["ok"] for r in out))
    return {"risultati": [{**r, "nome": USI[r["uso"]]} for r in out]}
