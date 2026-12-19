"""What the portal shows of the protection: the mark on the headlines and the list of the withheld texts. The owner
sees the text (plain, escaped by the page; what was invisible is dropped or spelled out), the agents never do."""

import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.protezione import registro, schemi
from smtrading.protezione.guardia import impronta
from smtrading.protezione.models import TestoSospetto

log = logging.getLogger(__name__)

GIORNI = 30


def _perche(motivi: Any) -> list[str]:
    return [schemi.MOTIVI.get(m, m) for m in motivi or []]


async def marca(session: AsyncSession, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`items` ({headline, source?, summary?…}) with `sospetta` {motivi, trattenuta} on those withheld from the agents
    and, `trattenuta` false, on those the local model only flagged."""
    if not items or not await registro.acceso(session):
        return items
    chiavi = [impronta(i["headline"]) for i in items]
    noti = {k: m for k, m in (await session.execute(select(TestoSospetto.impronta, TestoSospetto.motivi).where(
        TestoSospetto.impronta.in_(chiavi), TestoSospetto.liberato_at.is_(None)))).all()}
    esiti = await registro.esamina(session, [(i["headline"], i.get("source"), (i.get("summary"),)) for i in items])
    out = []
    for k, i, e in zip(chiavi, items, esiti, strict=True):
        noto = set(noti.get(k) or [])
        if e.trattenuta or "modello" in noto:
            motivi = sorted(set(e.motivi) | noto) if e.trattenuta else ["modello"]
            i = {**i, "headline": schemi.leggibile(i["headline"]),
                 "sospetta": {"motivi": _perche(motivi), "trattenuta": e.trattenuta}}
            if i.get("summary"):
                i["summary"] = schemi.leggibile(i["summary"])
        out.append(i)
    return out


async def elenco(session: AsyncSession) -> dict[str, Any]:
    righe = await registro.recenti(session, datetime.now(UTC), giorni=GIORNI)
    return {"attiva": await registro.acceso(session), "giorni": GIORNI, "items": [
        {"id": r.id, "versione": registro.versione(r), "titolo": schemi.leggibile(r.titolo) or None,
         "estratto": schemi.leggibile(r.estratto) or None, "fonte": schemi.leggibile(r.fonte) or None,
         "simboli": list(r.simboli or []), "motivi": _perche(r.motivi), "da": r.da, "strumento": r.strumento,
         "volte": r.volte, "trovato_at": r.trovato_at.isoformat(),
         "trattenuto": r.da != "modello" and r.liberato_at is None,
         "liberato_at": r.liberato_at.isoformat() if r.liberato_at else None, "liberato_da": r.liberato_da}
        for r in righe]}
