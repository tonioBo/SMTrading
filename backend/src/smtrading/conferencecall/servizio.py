"""The calls' store (uso n. 8): requests in, cards and transcripts out.

- `richiedi`: queues a call (the owner's, an agent's, or one found on SEC EDGAR); exactly one of `audio_url`,
  `testo_url`, `testo` (a transcript, `origine_url` optional) or `trascrizione_asr` (an audio file already
  transcribed by the CLI); the same symbol + URL/text is never queued twice (returns the existing row, new=False).
  URLs must be https here; the full check (public host) is at download (`fonti.controlla_url`).
- `prossima`: the oldest call in the queue the job can work on now (an audio call only with the ASR available).
- `scheda_di`: the agents' view (MCP get_call_summary): the newest ready card of a symbol (or of a period) and the
  calls still waiting, English keys around the Italian card, never the transcript.
- `trascrizioni` / `trascrizione`: **the read functions for uso n. 7** (surprise prediction from the previous calls):
  the stored transcripts of a symbol, newest call first, with their card.

Nothing here touches orders, risk or portfolios."""

import hashlib
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.conferencecall.models import FONTI, ConferenceCall

MAX_TENTATIVI = 3
AGENT_DAILY_MAX = 10
MAX_TESTO_CHARS = 400_000  # about five hours of speech
MAX_PENDING_SHOWN = 5
NOTE = ("Prepared by SMTrading's local model from the call's transcript (Italian card). Numbers with verified=false "
        "were NOT found in the transcript: treat them as unreliable. Context for analysis, never an order signal.")


class RichiestaNonValida(ValueError):
    """A request that cannot be queued (plain Italian)."""


@dataclass(frozen=True)
class Trascrizione:
    id: int
    symbol: str
    periodo: str | None
    data_call: date | None
    testo: str
    fonte: str
    origine_url: str | None
    trascrizione_da: str | None
    scheda: dict[str, Any] | None
    creata_at: datetime


def _symbol(v: Any) -> str:
    s = str(v or "").strip().upper()
    if not s or len(s) > 32 or any(c.isspace() for c in s):
        raise RichiestaNonValida("simbolo non valido")
    return s


def _url(v: str) -> str:
    u = v.strip()
    if not u.lower().startswith("https://") or len(u) > 2000:
        raise RichiestaNonValida("serve un indirizzo https (al massimo 2000 caratteri)")
    return u


def chiave_di(symbol: str, what: str) -> str:
    return hashlib.sha256(f"{symbol}\n{' '.join(what.split())}".encode()).hexdigest()


async def richiedi(session: AsyncSession, *, symbol: str, fonte: str, audio_url: str | None = None,
                   testo_url: str | None = None, testo: str | None = None, trascrizione_asr: str | None = None,
                   origine_url: str | None = None, modello_asr: str | None = None, periodo: str | None = None,
                   data_call: date | None = None, richiesta_da: str | None = None) -> tuple[ConferenceCall, bool]:
    """(the row, whether it is new). RichiestaNonValida on a bad request."""
    sym = _symbol(symbol)
    if fonte not in FONTI:
        raise RichiestaNonValida("fonte sconosciuta")
    given = {k: v for k, v in (("audio", audio_url), ("testo_url", testo_url), ("testo", testo),
                               ("file", trascrizione_asr)) if v is not None and str(v).strip()}
    if len(given) != 1:
        raise RichiestaNonValida("indica uno solo fra audio_url, testo_url e testo")
    [(ingresso, value)] = given.items()
    value = str(value)
    url = _url(value) if ingresso in ("audio", "testo_url") else (_url(origine_url) if origine_url else None)
    text = value.strip()[:MAX_TESTO_CHARS] if ingresso in ("testo", "file") else None
    key = chiave_di(sym, url or text or "")
    existing = await session.scalar(select(ConferenceCall).where(ConferenceCall.chiave == key))
    if existing is not None:
        return existing, False
    now = datetime.now(UTC)
    p = (periodo or "").strip()[:16] or None
    row = ConferenceCall(symbol=sym, periodo=p, data_call=data_call, fonte=fonte, ingresso=ingresso,
                         origine_url=url, chiave=key, stato="in_coda", tentativi=0,
                         trascrizione=text, trascrizione_da=None if text is None else (
                             "asr" if ingresso == "file" else "testo"),
                         modello_asr=modello_asr if ingresso == "file" else None,
                         trascritta_at=now if text is not None else None,
                         richiesta_da=(richiesta_da or "")[:200] or None)
    session.add(row)
    await session.flush()
    return row, True


async def richieste_agenti_da(session: AsyncSession, since: datetime) -> int:
    return int(await session.scalar(select(func.count()).select_from(ConferenceCall).where(
        ConferenceCall.fonte == "agente", ConferenceCall.creata_at >= since)) or 0)


def inizio_giorno(now: datetime) -> datetime:
    return datetime.combine(now.astimezone(UTC).date(), time(0), tzinfo=UTC)


async def prossima(session: AsyncSession, *, con_asr: bool) -> ConferenceCall | None:
    where = [ConferenceCall.stato == "in_coda"]
    if not con_asr:
        where.append(or_(ConferenceCall.ingresso != "audio", ConferenceCall.trascrizione.is_not(None)))
    return await session.scalar(select(ConferenceCall).where(*where)
                                .order_by(ConferenceCall.creata_at, ConferenceCall.id).limit(1))


async def audio_in_coda(session: AsyncSession) -> bool:
    return bool(await session.scalar(select(func.count()).select_from(ConferenceCall).where(
        ConferenceCall.stato == "in_coda", ConferenceCall.ingresso == "audio",
        ConferenceCall.trascrizione.is_(None))))


async def in_coda(session: AsyncSession) -> int:
    return int(await session.scalar(select(func.count()).select_from(ConferenceCall).where(
        ConferenceCall.stato == "in_coda")) or 0)


def _iso(v: Any) -> str | None:
    return None if v is None else v.isoformat()


def dto(r: ConferenceCall, *, con_testo: bool = False) -> dict[str, Any]:
    """The portal's view of a row (Italian keys)."""
    out = {"id": r.id, "simbolo": r.symbol, "periodo": r.periodo, "data_call": _iso(r.data_call), "fonte": r.fonte,
           "ingresso": r.ingresso, "origine_url": r.origine_url, "stato": r.stato, "tentativi": r.tentativi,
           "errore": r.errore, "trascrizione_da": r.trascrizione_da, "modello_asr": r.modello_asr,
           "modello_llm": r.modello_llm, "richiesta_da": r.richiesta_da, "creata_at": _iso(r.creata_at),
           "trascritta_at": _iso(r.trascritta_at), "riassunta_at": _iso(r.riassunta_at),
           "caratteri": len(r.trascrizione) if r.trascrizione else 0, "scheda": r.scheda}
    if con_testo:
        out["trascrizione"] = r.trascrizione
    return out


async def scheda_di(session: AsyncSession, symbol: str, periodo: str | None = None) -> dict[str, Any]:
    """The agents' view: {symbol, summary (null: none ready), pending [..], note}."""
    sym = _symbol(symbol)
    where = [ConferenceCall.symbol == sym, ConferenceCall.stato == "pronta"]
    if periodo and periodo.strip():
        where.append(ConferenceCall.periodo == periodo.strip())
    r = await session.scalar(select(ConferenceCall).where(*where).order_by(
        ConferenceCall.data_call.desc().nulls_last(), ConferenceCall.riassunta_at.desc(),
        ConferenceCall.id.desc()).limit(1))
    pending = (await session.scalars(select(ConferenceCall).where(
        ConferenceCall.symbol == sym, ConferenceCall.stato == "in_coda").order_by(ConferenceCall.id.desc())
        .limit(MAX_PENDING_SHOWN))).all()
    summary = None if r is None else {
        "id": r.id, "period": r.periodo, "call_date": _iso(r.data_call), "source": r.fonte,
        "source_url": r.origine_url, "transcript_from": r.trascrizione_da, "model": r.modello_llm,
        "summarised_at": _iso(r.riassunta_at), "card": r.scheda}
    return {"symbol": sym, "summary": summary,
            "pending": [{"id": p.id, "period": p.periodo, "requested_at": _iso(p.creata_at), "source": p.fonte,
                         "transcribed": p.trascrizione is not None} for p in pending],
            "note": NOTE}


def _tr(r: ConferenceCall) -> Trascrizione:
    return Trascrizione(id=r.id, symbol=r.symbol, periodo=r.periodo, data_call=r.data_call,
                        testo=r.trascrizione or "", fonte=r.fonte, origine_url=r.origine_url,
                        trascrizione_da=r.trascrizione_da, scheda=r.scheda, creata_at=r.creata_at)


async def trascrizioni(session: AsyncSession, symbol: str, *, limit: int = 8) -> list[Trascrizione]:
    """Uso n. 7: the stored transcripts of `symbol`, newest call first (call date, else request time), with their card
    when ready; calls not transcribed yet are left out."""
    rows = (await session.scalars(select(ConferenceCall).where(
        ConferenceCall.symbol == _symbol(symbol), ConferenceCall.trascrizione.is_not(None))
        .order_by(ConferenceCall.data_call.desc().nulls_last(), ConferenceCall.creata_at.desc(),
                  ConferenceCall.id.desc()).limit(max(1, min(limit, 100))))).all()
    return [_tr(r) for r in rows]


async def trascrizione(session: AsyncSession, call_id: int) -> Trascrizione | None:
    """Uso n. 7: one stored transcript by id; None when missing or not transcribed yet."""
    r = await session.get(ConferenceCall, call_id)
    return None if r is None or r.trascrizione is None else _tr(r)
