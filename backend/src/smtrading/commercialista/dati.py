"""Ciò che il fascicolo legge dal database, solo SELECT: eseguiti, commissioni, versamenti e dividendi di un conto
reale, i prezzi di chiusura, l'ultima lettura della cassa e delle quantità del broker.

Versamenti e dividendi sono quelli elencati dal broker (`cash_movements`), non le scritture del registro: una
correzione tecnica della cassa è registrata come versamento ma non lo è. eToro non dà un elenco: restano None."""

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.brokers.account_cash import CORRECTION_PREFIX
from smtrading.brokers.cash_movements import CAPITAL, DIVIDEND, INTEREST
from smtrading.brokers.live.models import CashMovement
from smtrading.brokers.models import BrokerLink, Reconciliation
from smtrading.commercialista.titoli import Titolo, classifica
from smtrading.engine.models import Fill
from smtrading.instruments.models import Instrument
from smtrading.ledger.models import Account, AccountKind, Journal, JournalLine, JournalType
from smtrading.portfolios.models import Portfolio
from smtrading.positions.models import Position
from smtrading.storico.models import Bar1d

BROKER = {"alpaca_live": "Alpaca", "etoro_live": "eToro"}
FUSI = {"Alpaca": ZoneInfo("America/New_York"), "eToro": ZoneInfo("Europe/Rome")}
PREZZO_GIORNI = 7  # una chiusura più vecchia non vale come prezzo di fine periodo
_FEE = re.compile(r"^commissione del broker (\w+) (\d{4}-\d\d-\d\d):")
_PAROLE_CONTO = {"alpaca", "etoro", "real", "reale", "live", "conto", "account"}
_ANOMALIE = {
    JournalType.CORPORATE_ACTION: "operazione sul capitale (frazionamento, cambio di sigla)",
    JournalType.LIQUIDATION: "liquidazione forzata", JournalType.RESET: "azzeramento del portafoglio",
}


@dataclass(frozen=True)
class Operazione:
    id: str
    ts: datetime  # nel fuso del broker
    giorno: date
    symbol: str
    lato: str  # buy | sell
    q: Decimal
    p: Decimal
    valuta: str
    fee: Decimal = Decimal(0)
    fee_valuta: str = "USD"


@dataclass(frozen=True)
class Commissione:
    """Una commissione addebitata a parte: di un giorno (REG e simili sulle vendite, CAT su tutto) o di un ordine."""

    tipo: str
    giorno: date | None
    importo: Decimal  # dollari, > 0
    operazione: str | None


@dataclass(frozen=True)
class Movimento:
    tipo: str  # DIV, DIVNRA, INT… del broker
    giorno: date
    symbol: str | None
    importo: Decimal
    valuta: str


@dataclass
class Registro:
    id: str
    broker: str
    persona: str
    operazioni: list[Operazione]
    commissioni: list[Commissione]
    versamenti: list[tuple[date, Decimal]] | None
    movimenti: list[Movimento] | None
    titoli: dict[str, Titolo]
    prezzi: dict[str, dict[date, Decimal]]
    cassa_broker: Decimal | None
    letto_il: datetime | None
    quantita_broker: dict[str, Decimal] | None
    quantita_il: datetime | None
    correzioni: list[tuple[date, Decimal, str]] = field(default_factory=list)
    anomalie: list[str] = field(default_factory=list)


def persona_di(nome_conto: str) -> str:
    """L'intestatario, dal nome del collegamento tolte le parole del broker («eToro Prova real» → «Prova»)."""
    resto = [x for x in nome_conto.split() if x.lower() not in _PAROLE_CONTO]
    return " ".join(resto) or nome_conto


async def conti(session: AsyncSession) -> list[tuple[Portfolio, BrokerLink]]:
    """I portafogli sui conti con denaro vero, anche archiviati: la dichiarazione riguarda anche loro."""
    righe = await session.execute(
        select(Portfolio, BrokerLink).join(BrokerLink, BrokerLink.id == Portfolio.broker_link_id)
        .where(BrokerLink.live_state.is_not(None), BrokerLink.kind.in_(BROKER)).order_by(BrokerLink.kind, Portfolio.name))
    return [(p, b) for p, b in righe]


async def primo_anno(session: AsyncSession, portfolio_id: UUID) -> int | None:
    primo = await session.scalar(select(func.min(Fill.created_at)).where(Fill.portfolio_id == portfolio_id))
    return primo.year if primo else None


async def _commissioni(session: AsyncSession, pid: UUID, stornati) -> list[Commissione]:
    righe = await session.execute(
        select(Journal.reason, Journal.fill_id, Journal.created_at, func.sum(JournalLine.quantity))
        .join(JournalLine, JournalLine.journal_id == Journal.id).join(Account, Account.id == JournalLine.account_id)
        .where(Journal.type == JournalType.FEE, Account.portfolio_id == pid, Account.kind == AccountKind.cash,
               Account.asset == "USD", Journal.id.not_in(stornati))
        .group_by(Journal.id).order_by(Journal.seq))
    out = []
    for motivo, fill_id, _, importo in righe:
        m = _FEE.match(motivo or "")
        out.append(Commissione(m[1].upper(), date.fromisoformat(m[2]), -importo, None) if m else
                   Commissione("", None, -importo, str(fill_id) if fill_id else None))
    return out


async def _prezzi(session: AsyncSession, simboli: set[str], giorni: list[date]) -> dict[str, dict[date, Decimal]]:
    """Per ogni titolo e giorno chiesto, l'ultima chiusura non più vecchia di `PREZZO_GIORNI`."""
    out: dict[str, dict[date, Decimal]] = {s: {} for s in simboli}
    for g in giorni:
        righe = await session.execute(
            select(Bar1d.symbol, Bar1d.close).ext(distinct_on(Bar1d.symbol))
            .where(Bar1d.symbol.in_(simboli), Bar1d.day <= g, Bar1d.day > g - timedelta(days=PREZZO_GIORNI))
            .order_by(Bar1d.symbol, Bar1d.day.desc()))
        for s, close in righe:
            out[s][g] = close
    return out


async def raccogli(session: AsyncSession, portafoglio: Portfolio, link: BrokerLink, giorni_prezzo: list[date]) -> Registro:
    pid, broker = portafoglio.id, BROKER[link.kind]
    fuso = FUSI[broker]
    righe = (await session.execute(
        select(Fill, Instrument).join(Instrument, Instrument.symbol == Fill.symbol)
        .where(Fill.portfolio_id == pid).order_by(Fill.created_at, Fill.id))).all()
    operazioni, titoli = [], {}
    for f, i in righe:
        ts = f.created_at.astimezone(fuso)
        operazioni.append(Operazione(str(f.id), ts, ts.date(), f.symbol, f.side.value, f.qty, f.price, i.currency,
                                     f.fee_amount, f.fee_currency))
        titoli[i.symbol] = classifica(i.symbol, i.name, i.asset_class.value, i.sector)

    versamenti = movimenti = None
    if broker == "Alpaca":
        mosse = (await session.scalars(select(CashMovement).where(CashMovement.link_id == link.id)
                                       .order_by(CashMovement.day, CashMovement.id))).all()
        versamenti = [(m.day, m.amount) for m in mosse if m.kind in CAPITAL and m.currency == "USD"]
        movimenti = [Movimento(m.kind, m.day, m.symbol, m.amount, m.currency) for m in mosse
                     if m.kind in DIVIDEND | INTEREST]
        for m in mosse:
            if m.symbol and m.symbol not in titoli and (i := await session.get(Instrument, m.symbol)) is not None:
                titoli[i.symbol] = classifica(i.symbol, i.name, i.asset_class.value, i.sector)

    stornati = select(Journal.reversed_journal_id).where(Journal.reversed_journal_id.is_not(None))
    del_conto = select(JournalLine.journal_id).join(Account, Account.id == JournalLine.account_id).where(
        Account.portfolio_id == pid)
    correzioni, anomalie = [], []
    speciali = await session.execute(
        select(Journal.type, Journal.created_at, Journal.reason, JournalLine.quantity)
        .join(JournalLine, JournalLine.journal_id == Journal.id)
        .join(Account, Account.id == JournalLine.account_id)
        .where(Account.portfolio_id == pid, Account.kind == AccountKind.cash, Journal.type == JournalType.DEPOSIT,
               Journal.reason.startswith(CORRECTION_PREFIX)).order_by(Journal.seq))
    for _, quando, motivo, quanto in speciali:
        correzioni.append((quando.astimezone(fuso).date(), quanto, motivo or ""))
    strani = await session.execute(
        select(Journal.type, Journal.created_at).where(
            Journal.id.in_(del_conto),
            or_(Journal.type.in_(_ANOMALIE), (Journal.type == JournalType.TRADE) & Journal.id.in_(stornati)))
        .order_by(Journal.seq))
    for tipo, quando in strani:
        cosa = _ANOMALIE.get(tipo, "operazione stornata nel registro")
        anomalie.append(f"{cosa[0].upper()}{cosa[1:]} del {quando.astimezone(fuso):%d/%m/%Y}: da controllare a mano.")

    foto = link.last_account_snapshot if isinstance(link.last_account_snapshot, dict) else {}
    cassa = foto.get("cash_available")
    controllo = await session.scalar(
        select(Reconciliation).where(Reconciliation.portfolio_id == pid, Reconciliation.broker_link_id == link.id)
        .order_by(Reconciliation.ts.desc()).limit(1))
    quantita = None
    if controllo is not None:
        quantita = {s: q for s, q in (await session.execute(
            select(Position.symbol, Position.qty).where(Position.portfolio_id == pid, Position.qty != 0))).all()}
        for d in controllo.diffs or []:
            if d.get("symbol") and d.get("broker") is not None:
                quantita[d["symbol"]] = Decimal(str(d["broker"]))
    return Registro(
        id=str(pid), broker=broker, persona=persona_di(link.name), operazioni=operazioni,
        commissioni=await _commissioni(session, pid, stornati), versamenti=versamenti, movimenti=movimenti, titoli=titoli,
        prezzi=await _prezzi(session, {o.symbol for o in operazioni}, giorni_prezzo),
        cassa_broker=Decimal(str(cassa)) if cassa is not None and foto.get("currency") == "USD" else None,
        letto_il=link.last_snapshot_at.astimezone(fuso) if link.last_snapshot_at else None, quantita_broker=quantita,
        quantita_il=controllo.ts.astimezone(fuso) if controllo else None, correzioni=correzioni, anomalie=anomalie)
