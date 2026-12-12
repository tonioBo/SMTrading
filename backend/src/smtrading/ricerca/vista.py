"""What the portal (`GET /api/ricerca`) and the agents (`get_research_candidates`) read of the Ricerca notturna, and
the families suggested by an admin or the Sperimentatore (`suggerisci`)."""

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.backtest import combinata, strategies
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.consensi import service as consensi
from smtrading.instruments.models import Instrument
from smtrading.mcp.dto import to_jsonable
from smtrading.portfolios.models import Portfolio
from smtrading.ricerca import soglie, spazio
from smtrading.ricerca.models import (
    IN_ATTESA,
    IN_PROVA,
    NON_FUNZIONA,
    PROPOSTA,
    STATI,
    RicercaCandidata,
    RicercaFamiglia,
    RicercaNotte,
)

NOTTI = 14
CANDIDATE = 200
MAX_NOTA = 300
MAX_SIMBOLI = 20


def _invalid(field: str, message: str) -> SMTError:
    return SMTError(ErrorCode.INVALID_ORDER, message, {"field": field})


def _notte(n: RicercaNotte) -> dict:
    return {"notte": n.notte, "stato": n.stato, "inizio": n.inizio, "fine": n.fine, "famiglie": n.famiglie,
            "combinazioni": n.combinazioni, "candidate": n.candidate, "scartate": n.scartate,
            "secondi": n.secondi, "processi": n.processi, "avvisi": n.avvisi or []}


def _candidata(c: RicercaCandidata, portfolios: dict, consensi_: dict) -> dict:
    p = portfolios.get(c.portafoglio_id)
    consenso = consensi_.get(c.ref)
    return {"ref": c.ref, "nome": c.nome, "descrizione": c.descrizione, "stato": c.stato, "motivo": c.motivo,
            "strategia": c.strategia, "params": c.params, "simboli": c.simboli, "valuta": c.valuta,
            "genitore_ref": c.genitore_ref, "notte": c.notte, "metriche": c.metriche, "controlli": c.controlli,
            "dsr": c.dsr, "criteri": c.criteri,
            "portafoglio": {"id": p.id, "name": p.name} if p is not None else None,
            "in_attesa_dal": c.in_attesa_dal, "in_prova_dal": c.in_prova_dal, "proposta_at": c.proposta_at,
            "approvata_at": c.approvata_at, "chiusa_at": c.chiusa_at, "consenso": consenso,
            "reale_dal": consenso["deciso_at"] if consenso and consenso["stato"] == "si" else None}


def _famiglia(f: RicercaFamiglia) -> dict:
    return {"chiave": f.chiave, "nome": f.nome or f.chiave, "tipo": f.tipo, "strategia": f.strategia,
            "simboli": f.simboli, "motivo": f.motivo, "quando": f.verdetto_at, "prove_totali": f.prove_totali,
            "suggerita_da": f.suggerita_da, "nota": f.nota, "ultima_notte": f.ultima_notte}


def soglie_dto() -> dict:
    return {"finestra": f"{soglie.INIZIO:%H:%M}–{soglie.FINE:%H:%M}", "processi": soglie.PROCESSI,
            "min_finestre_positive": float(soglie.MIN_FINESTRE_POSITIVE), "plateau": soglie.PLATEAU_TOLLERANZA,
            "min_simboli_positivi": soglie.MIN_SIMBOLI_POSITIVI, "max_quota_simbolo": soglie.MAX_QUOTA_SIMBOLO,
            "min_dsr": soglie.MIN_DSR, "min_operazioni": soglie.MIN_OPERAZIONI, "max_drawdown": soglie.MAX_DRAWDOWN,
            "max_correlazione": soglie.MAX_CORRELAZIONE, "max_settimana": soglie.MAX_SETTIMANA,
            "max_in_prova": soglie.MAX_IN_PROVA, "scadenza_attesa_giorni": soglie.SCADENZA_ATTESA_GIORNI,
            "giorni_prova": soglie.GIORNI_PROVA, "giorni_stallo": soglie.GIORNI_STALLO,
            "capitale": soglie.CAPITALE}


async def panoramica(session: AsyncSession, *, stato: str | None = None, now: datetime | None = None,
                     portale: bool = True) -> dict:
    """`portale` False for the agents: without who answered for the real accounts."""
    now = now or datetime.now(UTC)
    if stato is not None and stato not in STATI:
        raise _invalid("stato", f"stato: uno di {', '.join(STATI)}")
    notti = list(await session.scalars(select(RicercaNotte).order_by(RicercaNotte.notte.desc()).limit(NOTTI)))
    q = select(RicercaCandidata).order_by(RicercaCandidata.id.desc()).limit(CANDIDATE)
    if stato is not None:
        q = q.where(RicercaCandidata.stato == stato)
    cands = list(await session.scalars(q))
    live = list(await session.scalars(select(RicercaCandidata).where(
        RicercaCandidata.stato.in_((IN_ATTESA, IN_PROVA, PROPOSTA)))))
    pids = {c.portafoglio_id for c in cands + live if c.portafoglio_id}
    portfolios = {p.id: p for p in await session.scalars(select(Portfolio).where(Portfolio.id.in_(pids)))} \
        if pids else {}
    risposte = {c.ref: consensi.dto(await consensi.stato(session, c.ref), portale=portale)
                for c in {c.id: c for c in cands + live}.values()
                if c.stato == PROPOSTA and c.approvata_at is not None}
    attesa = sorted((c for c in live if c.stato == IN_ATTESA), key=lambda c: (-c.dsr, c.id))
    in_prova = sorted((c for c in live if c.stato in (IN_PROVA, PROPOSTA)), key=lambda c: c.id)
    dead = list(await session.scalars(select(RicercaFamiglia).where(
        RicercaFamiglia.verdetto == NON_FUNZIONA,
        RicercaFamiglia.verdetto_at >= now - timedelta(days=soglie.SALTA_NON_FUNZIONA_GIORNI))
        .order_by(RicercaFamiglia.verdetto_at.desc()).limit(CANDIDATE)))
    sug = list(await session.scalars(select(RicercaFamiglia).where(RicercaFamiglia.suggerita_da.is_not(None))
                                     .order_by(RicercaFamiglia.creata_at.desc()).limit(50)))
    return to_jsonable({
        "notti": [_notte(n) for n in notti],
        "candidate": [_candidata(c, portfolios, risposte) for c in cands],
        "attesa": [_candidata(c, portfolios, risposte) for c in attesa],
        "in_prova": [_candidata(c, portfolios, risposte) for c in in_prova],
        "non_funziona": [_famiglia(f) for f in dead],
        "suggerite": [_famiglia(f) for f in sug],
        "soglie": soglie_dto(),
    })


def _scelta(value: Any, allowed: dict | tuple, field: str) -> str | None:
    if value in (None, ""):
        return None
    if not isinstance(value, str) or value not in allowed:
        raise _invalid(field, f"{field}: uno di {', '.join(allowed)}")
    return value


async def suggerisci(session: AsyncSession, dati: dict[str, Any], da: str) -> RicercaFamiglia:
    """A family to try at the next nights (the caller commits). {strategia, simboli, entrata?, uscita?, filtro?,
    nota?}; INVALID_ORDER in Italian on anything wrong."""
    strategia = dati.get("strategia")
    allowed = [s for s in strategies.STRATEGIES if s not in strategies.IMMEDIATE and s != "lab"] + [combinata.TYPE]
    if not isinstance(strategia, str) or strategia not in allowed:
        raise _invalid("strategia", f"strategia: una di {', '.join(sorted(allowed))}")
    raw = dati.get("simboli")
    if not isinstance(raw, list) or not raw or len(raw) > MAX_SIMBOLI or not all(isinstance(s, str) for s in raw):
        raise _invalid("simboli", f"simboli: da 1 a {MAX_SIMBOLI} simboli")
    simboli = sorted({s.strip().upper() for s in raw if s.strip()})
    known = set(await session.scalars(select(Instrument.symbol).where(Instrument.symbol.in_(simboli))))
    unknown = [s for s in simboli if s not in known]
    if unknown or not simboli:
        raise _invalid("simboli", f"simboli sconosciuti: {', '.join(unknown) or 'nessuno'}")
    nota = dati.get("nota")
    if nota is not None and (not isinstance(nota, str) or len(nota) > MAX_NOTA):
        raise _invalid("nota", f"nota: al massimo {MAX_NOTA} caratteri")
    ricetta: dict[str, Any] = {"strategia": strategia}
    if strategia == combinata.TYPE:
        ricetta |= {"entrata": _scelta(dati.get("entrata"), spazio.GRIGLIE_ENTRATA, "entrata") or "rsi",
                    "uscita": _scelta(dati.get("uscita"), spazio.GRIGLIE_USCITA, "uscita") or "media",
                    "filtro": _scelta(dati.get("filtro"), spazio.GRIGLIE_FILTRO, "filtro") or "nessuno"}
    pending = await session.scalar(select(func.count()).select_from(RicercaFamiglia).where(
        RicercaFamiglia.suggerita_da.is_not(None), RicercaFamiglia.ultima_notte.is_(None))) or 0
    if pending >= soglie.MAX_SUGGERITE:
        raise _invalid("strategia", f"già {pending} famiglie suggerite in attesa della prossima notte")
    valuta = await session.scalar(select(Instrument.currency).where(Instrument.symbol == simboli[0])) or ""
    f = spazio.famiglia_suggerita({**ricetta, "simboli": simboli}, valuta)
    row = await session.get(RicercaFamiglia, f.chiave)
    if row is None:
        row = RicercaFamiglia(chiave=f.chiave, tipo=f.tipo, strategia=f.strategia, nome=f.nome[:300],
                              ricetta=to_jsonable(ricetta), simboli=list(f.simboli), valuta=valuta,
                              prove_totali=0, somma_sharpe=0.0, somma_sharpe2=0.0)
        session.add(row)
    row.suggerita_da, row.nota, row.ultima_notte = da[:128], (nota or None), None
    row.ricetta = to_jsonable(ricetta)
    await session.flush()
    return row


def famiglia_dto(f: RicercaFamiglia) -> dict:
    return to_jsonable(_famiglia(f))
