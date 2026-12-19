"""The cards of uso 6 in the database (`document_cards`): what the job stores, what the agents and the other uses read.

Read API (the MCP tool `get_document_cards`, and uso 7 «prima dei conti»):
- `read_cards(session, symbol, since=None, limit=20)` → the cards read ok of `symbol` (documents dated on or after
  `since`), newest document first, each as `card_dto`;
- `latest_by_symbol(session, symbols, since, per_symbol=5)` → {symbol: [card_dto, …]} for several symbols at once;
- `schede_recenti(session, symbol, *, giorni)` → uso 7's hook (`primadeiconti.documenti.AGGANCIO`): the cards of the
  last `giorni` days in short, [{titolo, data "YYYY-MM-DD", tipo, sintesi, link}] (`scheda_breve`).

card_dto: {simbolo, fonte, tipo, voci, titolo, data, link, impatto, motivo, fatti_chiave: [{testo, numeri}],
segnali_allarme: [{tipo, fonte, citazione?, voce?}], fatti_scartati, modello, letto_at}, and for a document with PDFs
(E22) allegati: [{link, pagine, pagine_trattenute, pagine_non_aperte?, testo_troncato?, parole_invisibili?, errore?}]
(the last ones only when something is missing) and letti_da_immagine: {avviso, modello, pagine_lette, pagine_non_lette, pagine_trattenute, valori_scartati, motivo?, fatti: [{testo, numeri, pagina, file}]}: figures read from pictures, never
verified, every `testo` starting with the mark (`visione.MARCHIO`); they never enter fatti_chiave. The model's reading, never
an order: the numbers were found verbatim in the document, the rest is the model's opinion.

Settings in `app_settings`: STATE_KEY (the job's state, written by `documenti.job`), FONTI_UE_KEY ({symbol: [the
issuer's official RSS feed URL]}, empty: the owner fills it after checking each site's terms)."""

from collections.abc import Iterable
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.documenti.fonti import Documento
from smtrading.documenti.models import DocumentCard
from smtrading.newsllm.settings import _get, _put

STATE_KEY = "documenti.state"
FONTI_UE_KEY = "documenti.fonti_ue"
ROME = ZoneInfo("Europe/Rome")
MAX_LIMIT = 100


def card_dto(c: DocumentCard) -> dict[str, Any]:
    s = c.scheda or {}
    return {"simbolo": c.simbolo, "fonte": c.fonte, "tipo": c.tipo, "voci": list(c.voci or []), "titolo": c.titolo,
            "data": c.data.isoformat(), "link": c.link, "impatto": c.impatto, "motivo": s.get("motivo"),
            "fatti_chiave": s.get("fatti_chiave") or [], "segnali_allarme": s.get("segnali_allarme") or [],
            "fatti_scartati": s.get("fatti_scartati", 0), "modello": c.modello,
            "letto_at": c.letto_at.isoformat() if c.letto_at else None,
            **{k: s[k] for k in ("allegati", "letti_da_immagine") if s.get(k)}}


async def read_cards(session: AsyncSession, symbol: str, since: date | None = None,
                     limit: int = 20) -> list[dict[str, Any]]:
    sym = (symbol or "").strip().upper()
    if not sym:
        return []
    where = [DocumentCard.simbolo == sym, DocumentCard.esito == "ok"]
    if since is not None:
        where.append(DocumentCard.data >= since)
    rows = await session.scalars(select(DocumentCard).where(*where)
                                 .order_by(DocumentCard.data.desc(), DocumentCard.id.desc())
                                 .limit(max(1, min(int(limit), MAX_LIMIT))))
    return [card_dto(c) for c in rows]


SINTESI_FATTI = 2  # the key facts added to the motivo in uso 7's short card
SINTESI_MAX = 400


def scheda_breve(card: dict[str, Any]) -> dict[str, Any]:
    """A card_dto in uso 7's short form: sintesi = the motivo plus the first SINTESI_FATTI key facts, short."""
    parts = [card.get("motivo") or ""] + [str((f or {}).get("testo") or "")
                                          for f in (card.get("fatti_chiave") or [])[:SINTESI_FATTI]]
    sintesi = " ".join(p.strip().rstrip(".") + "." for p in parts if p and p.strip())
    if len(sintesi) > SINTESI_MAX:
        sintesi = sintesi[:SINTESI_MAX - 1].rstrip() + "…"
    return {"titolo": card.get("titolo") or card.get("tipo") or "", "data": card.get("data"), "tipo": card.get("tipo"),
            "sintesi": sintesi or None, "link": card.get("link")}


async def schede_recenti(session: AsyncSession, symbol: str, *, giorni: int) -> list[dict[str, Any]]:
    """Uso 7's hook («prima dei conti», `primadeiconti.documenti.AGGANCIO`): the cards read ok of `symbol` dated in
    the last `giorni` days (Rome), newest first, as `scheda_breve`."""
    since = datetime.now(ROME).date() - timedelta(days=max(0, int(giorni)))
    return [scheda_breve(c) for c in await read_cards(session, symbol, since)]


async def latest_by_symbol(session: AsyncSession, symbols: Iterable[str], since: date | None = None,
                           per_symbol: int = 5) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for sym in dict.fromkeys(s.strip().upper() for s in symbols if s and s.strip()):
        out[sym] = await read_cards(session, sym, since, per_symbol)
    return out


async def known(session: AsyncSession, docs: list[Documento]) -> set[tuple[str, str]]:
    """The (fonte, chiave) of `docs` that already have a card (ok or errore): never read again."""
    if not docs:
        return set()
    keys = list({(d.fonte, d.chiave) for d in docs})
    found: set[tuple[str, str]] = set()
    for i in range(0, len(keys), 500):
        rows = await session.execute(select(DocumentCard.fonte, DocumentCard.chiave)
                                     .where(tuple_(DocumentCard.fonte, DocumentCard.chiave).in_(keys[i:i + 500])))
        found |= {(f, k) for f, k in rows}
    return found


async def store(sm: async_sessionmaker[AsyncSession], doc: Documento, values: dict[str, Any]) -> int | None:
    """One card (`values`: esito, modello, versione, …), the first one wins."""
    async with sm() as s:
        rid = await s.scalar(insert(DocumentCard).values(
            simbolo=doc.simbolo[:32], fonte=doc.fonte, chiave=doc.chiave[:500], tipo=doc.tipo[:16], voci=doc.voci,
            titolo=(doc.titolo or "")[:500] or None, data=doc.data, link=doc.link[:500], **values)
            .on_conflict_do_nothing(constraint="uq_document_cards_fonte_chiave").returning(DocumentCard.id))
        await s.commit()
        return rid


async def fonti_ue(session: AsyncSession) -> dict[str, list[str]]:
    raw = await _get(session, FONTI_UE_KEY)
    if not isinstance(raw, dict):
        return {}
    return {str(k).strip().upper(): [u for u in v if isinstance(u, str) and u.startswith(("https://", "http://"))]
            for k, v in raw.items() if isinstance(v, list)}


async def load_state(session: AsyncSession) -> dict[str, Any]:
    raw = await _get(session, STATE_KEY)
    return dict(raw) if isinstance(raw, dict) else {}


async def save_state(session: AsyncSession, state: dict[str, Any]) -> None:
    await _put(session, STATE_KEY, state)


async def stato(session: AsyncSession, now: datetime | None = None) -> dict[str, Any]:
    """For «Elaborazioni GPU»: the cards kept, those read today (Rome), the last round and its outcome."""
    now = now or datetime.now(UTC)
    midnight = datetime.combine(now.astimezone(ROME).date(), time(0), tzinfo=ROME).astimezone(UTC)
    st = await load_state(session)
    count = lambda *w: session.scalar(select(func.count()).select_from(DocumentCard).where(
        DocumentCard.esito == "ok", *w))
    return {"schede": int(await count() or 0), "schede_oggi": int(await count(DocumentCard.letto_at >= midnight) or 0),
            "ultimo_giro": st.get("ultimo_giro"), "esito": st.get("esito"),
            "pdf": st.get("pdf")}
