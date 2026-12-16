"""The reads of the five pieces of information: for the job (the symbols, the bank's previous document) and for the
agents' read-only MCP tools (`mcp.tools_informazioni`, `get_economic_calendar`). Only SMTrading's database: no source
is called, nothing is written."""

from collections import defaultdict
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.informazioni import insider, legami
from smtrading.informazioni.models import (
    EsitoMacro,
    Legame,
    LetturaLegami,
    NotaBanca,
    OperazioneInsider,
)
from smtrading.instruments.service import canonical_symbol
from smtrading.newsllm import agenti
from smtrading.newsllm.models import NewsClassification
from smtrading.portfolios.models import Portfolio, PortfolioStatus
from smtrading.positions.models import Position

MAX_DAYS_BANCHE = 30
MAX_DAYS_INSIDER = 365
NEWS_LINK_DAYS = 90
GRAVI_DAYS = 7
MAX_GRAVI = 10
NOTA_BANCHE = ("Documenti di Fed e BCE letti dal modello locale di SMTrading: tono falco/colomba/neutro, decisione sui "
               "tassi, cosa cambia per i mercati, novità rispetto al documento precedente. Opinione del modello, non "
               "un segnale d'ordine: in caso di dubbio leggi il documento (link).")
NOTA_INSIDER = ("Form 4 SEC letti dal codice (numeri esatti, solo USA). Conta di più un acquisto sul mercato (P) di "
                "una vendita: le vendite con piano 10b5-1 sono programmate mesi prima; assegnazioni (A), esercizi (M) "
                "e tasse (F) non sono scelte di mercato. Informazione, mai un ordine.")
NOTA_LEGAMI = ("Legami dal bilancio annuale (letto dal modello locale, ogni nome controllato nel testo) e dalle "
               "notizie classificate (ultimi 90 giorni). Il ruolo è l'opinione del modello: può sbagliarlo (un "
               "partner letto come cliente, un prodotto come concorrente) e molti bilanci non nominano fornitori e "
               "clienti: elenco vuoto non vuol dire «nessun legame». Una notizia grave su un legato può toccare il titolo: "
               "verificala prima di agire. Informazione, mai un ordine.")


def _iso(t: datetime | None) -> str | None:
    return t.astimezone(UTC).isoformat() if t else None


def _num(v: Decimal | None) -> str | None:
    return None if v is None else format(v.normalize(), "f")


# --- for the job ---------------------------------------------------------------------------------------------------------
async def simboli_osservati(session: AsyncSession) -> list[str]:
    """The titles that matter (held, watched, the strategies' universes; the real-money holdings first)."""
    from smtrading.umore.servizio import symbols_that_matter

    return await symbols_that_matter(session)


async def simboli_tenuti(session: AsyncSession) -> list[str]:
    """The titles held on any portfolio that is not archived."""
    rows = await session.scalars(
        select(Position.symbol).join(Portfolio, Portfolio.id == Position.portfolio_id)
        .where(Position.qty != 0, Portfolio.status != PortfolioStatus.archived).distinct())
    return sorted({canonical_symbol(s) for s in rows})


async def precedente_banca(sm: async_sessionmaker[AsyncSession], doc: NotaBanca) -> dict[str, Any] | None:
    async with sm() as s:
        prev = await s.scalar(select(NotaBanca).where(
            NotaBanca.banca == doc.banca, NotaBanca.esito == "ok", NotaBanca.pubblicato_at < doc.pubblicato_at)
            .order_by(NotaBanca.pubblicato_at.desc()).limit(1))
    if prev is None:
        return None
    return {"titolo": prev.titolo, "data": prev.pubblicato_at.date().isoformat(), "tono": prev.tono,
            "cosa_cambia": prev.cosa_cambia}


# --- get_central_banks -----------------------------------------------------------------------------------------------------
async def note_banche(session: AsyncSession, *, days: int, banca: str | None, now: datetime) -> dict[str, Any]:
    q = select(NotaBanca).where(NotaBanca.pubblicato_at >= now - timedelta(days=days), NotaBanca.esito == "ok")
    if banca:
        q = q.where(NotaBanca.banca == banca)
    rows = list(await session.scalars(q.order_by(NotaBanca.pubblicato_at.desc())))
    docs = []
    for r in rows:
        d: dict[str, Any] = {"banca": r.banca, "tipo": r.tipo, "titolo": r.titolo, "data": _iso(r.pubblicato_at),
                             "tono": r.tono, "cosa_cambia": r.cosa_cambia, "link": r.link}
        if r.decisione:
            d["decisione"] = r.decisione
        if r.novita:
            d["novita"] = r.novita
        docs.append(d)
    return {"giorni": days, "banca": banca, "documenti": docs, "nota": NOTA_BANCHE}


# --- get_economic_calendar ------------------------------------------------------------------------------------------------
async def esiti_macro(session: AsyncSession, keys: Iterable[str]) -> dict[str, dict[str, Any]]:
    """event key (`macro.chiave`) → what came out, for the events the job looked at."""
    keys = list(dict.fromkeys(keys))
    if not keys:
        return {}
    out = {}
    for r in await session.scalars(select(EsitoMacro).where(EsitoMacro.chiave.in_(keys))):
        if r.esito == "ok":
            d: dict[str, Any] = {"uscito": r.uscito, "come_scritto": r.uscito_testo,
                                 "rispetto_attese": r.rispetto_attese or "consenso non disponibile",
                                 "pressione_tassi": r.pressione_tassi}
            if r.lettura:
                d["lettura"] = r.lettura
            if (r.versione or "").startswith("fred:"):
                d["fonte"] = f"FRED (serie {r.versione[5:]}), calcolato dal codice"
                d.pop("come_scritto")
        elif r.esito == "non_trovato":
            d = {"uscito": None, "nota": "dato non trovato nelle notizie"}
        else:
            d = {"uscito": None, "nota": "in lettura"}
        out[r.chiave] = d
    return out


# --- get_insider_trades -----------------------------------------------------------------------------------------------------
async def operazioni_insider(session: AsyncSession, symbol: str, *, days: int, now: datetime) -> dict[str, Any]:
    sym = symbol.strip().upper()
    since = (now - timedelta(days=days)).date()
    rows = list(await session.scalars(select(OperazioneInsider).where(
        OperazioneInsider.simbolo == sym, OperazioneInsider.data >= since)
        .order_by(OperazioneInsider.data.desc(), OperazioneInsider.id)))
    ops = []
    tot: dict[str, dict[str, Any]] = defaultdict(lambda: {"operazioni": 0, "azioni": Decimal(0),
                                                         "valore": Decimal(0)})
    for r in rows:
        ops.append({"data": r.data.isoformat(), "persona": r.persona, "ruolo": r.ruolo, "codice": r.codice,
                    "operazione": insider.CODICI.get(r.codice, "altro"), "azioni": _num(r.azioni),
                    "prezzo": _num(r.prezzo), "azioni_dopo": _num(r.dopo), "piano_10b5_1": r.piano_10b5_1,
                    "depositato": r.depositato.isoformat() if r.depositato else None, "link": r.link})
        kind = ("acquisti_mercato" if r.codice == "P" else
                ("vendite_piano_10b5_1" if r.piano_10b5_1 else "vendite_mercato") if r.codice == "S" else None)
        if kind:
            t = tot[kind]
            t["operazioni"] += 1
            t["azioni"] += r.azioni or 0
            t["valore"] += (r.azioni or 0) * (r.prezzo or 0)
    riepilogo = {k: {"operazioni": v["operazioni"], "azioni": _num(v["azioni"]), "valore_usd": _num(v["valore"])}
                 for k, v in tot.items()}
    return {"symbol": sym, "giorni": days, "riepilogo": riepilogo, "operazioni": ops[:100], "nota": NOTA_INSIDER}


# --- get_company_links ------------------------------------------------------------------------------------------------------
async def legami_notizie(session: AsyncSession, symbol: str, since: datetime) -> list[dict[str, Any]]:
    sym = symbol.upper()
    rows = (await session.execute(select(NewsClassification.simbolo, NewsClassification.titoli).where(
        *agenti.current(), NewsClassification.classified_at >= since,
        or_(NewsClassification.simbolo == sym, NewsClassification.simboli.overlap([sym]))))).all()
    return legami.dalle_notizie(sym, [(m, t) for m, t in rows])


async def _bilancio(session: AsyncSession, sym: str) -> tuple[list[Legame], LetturaLegami | None]:
    rows = list(await session.scalars(select(Legame).where(Legame.simbolo == sym)
                                      .order_by(Legame.relazione, Legame.nome)))
    return rows, await session.get(LetturaLegami, sym)


async def legati(session: AsyncSession, sym: str, now: datetime) -> dict[str, str]:
    """{linked ticker: relation} of `sym` (annual report first, then the news)."""
    rows, _ = await _bilancio(session, sym)
    out = {r.legato: r.relazione for r in rows if r.legato and r.legato != sym}
    for n in await legami_notizie(session, sym, now - timedelta(days=NEWS_LINK_DAYS)):
        out.setdefault(n["legato"], n["relazione"])
    return out


async def legati_gravi(session: AsyncSession, symbols: Iterable[str], now: datetime) -> list[dict[str, Any]]:
    """The grave news (last GRAVI_DAYS) on a company linked to one of `symbols`: {simbolo (ours), legato, relazione,
    notizia}."""
    out: list[dict[str, Any]] = []
    for sym in sorted({s.upper() for s in symbols}):
        links = await legati(session, sym, now)
        if not links:
            continue
        for row, card in await agenti.gravi(session, list(links), now - timedelta(days=GRAVI_DAYS), MAX_GRAVI):
            hit = next((t for t in [card.get("simbolo_verificato"), *(row.symbols or [])] if t in links), None)
            hit = hit or next((t["simbolo"] for t in card.get("titoli") or [] if t.get("simbolo") in links), None)
            if hit is None:
                continue
            out.append({"simbolo": sym, "legato": hit, "relazione": links[hit],
                        "notizia": {"id": f"smt:{row.id}", "ts": _iso(row.published_at), "headline": row.title,
                                    "url": row.link, agenti.FIELD: card}})
    return out


async def legami_di(session: AsyncSession, symbol: str | None, now: datetime) -> dict[str, Any]:
    if symbol is None:
        held = await simboli_tenuti(session)
        return {"symbol": None, "titoli_tenuti": held, "notizie_gravi_legati": await legati_gravi(session, held, now),
                "nota": NOTA_LEGAMI}
    sym = symbol.strip().upper()
    rows, lettura = await _bilancio(session, sym)
    bilancio: dict[str, list[dict[str, Any]]] = {"fornitori": [], "clienti": [], "concorrenti": []}
    plural = {"fornitore": "fornitori", "cliente": "clienti", "concorrente": "concorrenti"}
    for r in rows:
        bilancio[plural[r.relazione]].append({"nome": r.nome, "ticker": r.legato})
    return {"symbol": sym,
            "dal_bilancio": {**bilancio, "documento": lettura.documento if lettura else None,
                             "letto_at": _iso(lettura.letto_at) if lettura else None,
                             "esito": lettura.esito if lettura else "non ancora letto"},
            "dalle_notizie": (await legami_notizie(session, sym, now - timedelta(days=NEWS_LINK_DAYS)))[:30],
            "notizie_gravi_legati": await legati_gravi(session, [sym], now),
            "nota": NOTA_LEGAMI}
