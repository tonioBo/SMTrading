"""Preparing and keeping a monthly report: used by the worker's job and by the portal's button. `prepara` reads and
draws (no transaction open while the model writes), `salva` keeps it in the caller's transaction: one row per month
and kind, replaced when prepared again; the closed month's report takes the place of its partial one too."""

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.goals.benchmark import BenchmarkSampler
from smtrading.goals.models import BENCHMARKS
from smtrading.mcp.dto import to_jsonable
from smtrading.newsllm import settings as gpu_settings
from smtrading.reports.pdf import pct, signed_money
from smtrading.resoconto.commento import FISSE, commenta, frasi_fisse
from smtrading.resoconto.dati import Mese, raccogli
from smtrading.resoconto.models import ResocontoMensile
from smtrading.resoconto.pdf import render_pdf

log = logging.getLogger(__name__)

STATO_KEY = "resoconto_mensile.stato"
ATTESA_KEY = "resoconto_mensile.attesa"
DOVE = "Portafogli → Resoconti mensili"


class DatiMancanti(Exception):
    """Some data are not there yet: the job tries again later (`voci`: what, in plain Italian)."""

    def __init__(self, voci: list[str]) -> None:
        super().__init__("; ".join(voci))
        self.voci = voci


@dataclass(frozen=True)
class Pronto:
    mese: Mese
    dati: dict[str, Any]
    pdf: bytes


def sintesi(d: dict[str, Any]) -> dict[str, Any]:
    """The numbers the page lists, as printed in the PDF."""
    t = d["total"]
    return to_jsonable({"risultato_eur": t["change_eur"], "risultato_pct": t["return_pct"],
                        "manca": d["manca"],
                        "operazioni_chiuse": d["chiuse"]["chiuse"]})


async def prepara(sm: async_sessionmaker[AsyncSession], redis: Any, qs: Any, m: Mese, now: datetime,
                  zone: ZoneInfo, *, completo: bool = False) -> Pronto:
    """`qs`: the market data router (prices, FX, daily bars of the indices). `completo`: DatiMancanti rather than a
    report with holes. The PDF is drawn with the fixed sentences before the model is asked: one that cannot be drawn
    never takes a turn of the card."""
    if hasattr(qs, "get_bars"):  # nothing samples the indices unless a goal needs one
        await BenchmarkSampler(sm, qs, zone).cover(BENCHMARKS, m.inizio, now)
    async with sm() as s:
        d = await raccogli(s, qs, m, now, zone, redis=redis)
    if completo and d["manca"]:
        raise DatiMancanti(d["manca"])
    d["commento"] = {"testo": frasi_fisse(d), "fonte": FISSE}
    pdf = await asyncio.to_thread(render_pdf, d)
    d["commento"] = await commenta(sm, redis, d)
    if d["commento"]["fonte"] != FISSE:
        pdf = await asyncio.to_thread(render_pdf, d)
    return Pronto(m, d, pdf)


async def salva(session: AsyncSession, p: Pronto, origine: str) -> int:
    """The row's id (the caller commits)."""
    values = {"fino_al": p.mese.fine, "origine": origine, "sintesi": sintesi(p.dati), "commento": p.dati["commento"],
              "pdf": p.pdf, "pdf_bytes": len(p.pdf), "creato_at": p.dati["generated_at"]}
    if not p.mese.parziale:
        await session.execute(delete(ResocontoMensile).where(ResocontoMensile.mese == p.mese.inizio,
                                                             ResocontoMensile.parziale.is_(True)))
    stmt = insert(ResocontoMensile).values(mese=p.mese.inizio, parziale=p.mese.parziale, **values)
    return await session.scalar(stmt.on_conflict_do_update(
        constraint="uq_resoconti_mensili_mese", set_=values).returning(ResocontoMensile.id))


async def salvato(session: AsyncSession, m: Mese) -> ResocontoMensile | None:
    return await session.scalar(select(ResocontoMensile).where(
        ResocontoMensile.mese == m.inizio, ResocontoMensile.parziale.is_(m.parziale)))


def messaggio(nome: str, s: dict[str, Any]) -> str:
    """The Telegram notice (plain text) from the stored `sintesi`, so it says the PDF's numbers."""
    def v(k: str) -> Decimal | None:
        return None if s.get(k) is None else Decimal(s[k])

    lines = [f"📄 Il resoconto di {nome} è pronto",
             (f"Conti reali: {signed_money(v('risultato_eur'))} ({pct(v('risultato_pct'))}), senza contare versamenti e "
             "prelievi")]
    if s.get("manca"):
        lines.append(f"Nel PDF mancano ancora: {'; '.join(s['manca'])}")
    lines.append(f"Si scarica in PDF dal portale: {DOVE}")
    return "\n".join(lines)


async def load_stato(session: AsyncSession) -> dict[str, Any]:
    raw = await gpu_settings._get(session, STATO_KEY)
    return dict(raw) if isinstance(raw, dict) else {}


async def save_stato(session: AsyncSession, esito: str, now: datetime, **extra: Any) -> None:
    await gpu_settings._put(session, STATO_KEY, {"esito": esito, "at": now.isoformat(), **extra})


async def load_attesa(session: AsyncSession, m: Mese) -> dict[str, Any]:
    """The automatic report's wait before the next try: {mese, tentativi, prossimo, esito}; {} for another month."""
    raw = await gpu_settings._get(session, ATTESA_KEY)
    return dict(raw) if isinstance(raw, dict) and raw.get("mese") == m.chiave else {}


async def save_attesa(session: AsyncSession, m: Mese, tentativi: int, prossimo: datetime, esito: str) -> None:
    await gpu_settings._put(session, ATTESA_KEY, {"mese": m.chiave, "tentativi": tentativi,
                                                  "prossimo": prossimo.isoformat(), "esito": esito})
