"""Ciò che il fascicolo legge dal database, solo SELECT: eseguiti, commissioni, versamenti e dividendi di un conto
reale, i prezzi di chiusura, l'ultima lettura della cassa e delle quantità del broker.

Versamenti e dividendi sono quelli elencati dal broker (`cash_movements`), non le scritture del registro: una
correzione tecnica della cassa è registrata come versamento ma non lo è. eToro non dà un elenco: restano None."""

import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, or_, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.brokers.account_cash import CORRECTION_PREFIX
from smtrading.brokers.cash_movements import CAPITAL, DIVIDEND, INTEREST
from smtrading.brokers.live.models import CashMovement
from smtrading.brokers.live.service import RECONCILED_AT_KEY
from smtrading.brokers.models import BrokerLink, Reconciliation
from smtrading.commercialista.titoli import Titolo, classifica
from smtrading.engine.models import Fill, Order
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
# registrazioni da controllare a mano; True = i costi dei lotti non sono più certi
_ANOMALIE = {
    JournalType.CORPORATE_ACTION: ("operazione sul capitale (frazionamento, cambio di sigla)", True),
    JournalType.LIQUIDATION: ("liquidazione forzata", False), JournalType.RESET: ("azzeramento del portafoglio", True),
}
# denaro vero: un eseguito del broker su un conto reale (o senza conto indicato: lo segnala `raccogli`)
_VERO = and_(Fill.source == "broker", or_(Order.broker_link_id.is_(None), BrokerLink.kind.in_(BROKER)))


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
    anomalie: list[tuple[date, str, bool]] = field(default_factory=list)  # giorno, che cosa, tocca i costi?
    confronto: str = "ok"  # l'ultimo confronto delle quantità con il broker: ok | non riuscito
    in_corso: list[str] = field(default_factory=list)  # titoli non confrontati: un ordine era in corso
    simulate: int = 0  # operazioni senza denaro vero, lasciate fuori


def persona_di(nome_conto: str) -> str:
    """L'intestatario, dal nome del collegamento tolte le parole del broker («eToro Prova real» → «Prova»)."""
    resto = [x for x in nome_conto.split() if x.lower() not in _PAROLE_CONTO]
    return " ".join(resto) or nome_conto


async def conti(session: AsyncSession) -> list[tuple[Portfolio, BrokerLink]]:
    """I portafogli sui conti con denaro vero, anche archiviati o non più collegati (allora con il conto dell'ultima
    operazione): la dichiarazione riguarda anche loro."""
    righe = list(await session.execute(
        select(Portfolio, BrokerLink).join(BrokerLink, BrokerLink.id == Portfolio.broker_link_id)
        .where(BrokerLink.live_state.is_not(None), BrokerLink.kind.in_(BROKER))))
    passati = await session.execute(
        select(Portfolio, BrokerLink).join(Order, Order.portfolio_id == Portfolio.id).join(Fill, Fill.order_id == Order.id)
        .join(BrokerLink, BrokerLink.id == Order.broker_link_id)
        .where(Fill.source == "broker", BrokerLink.kind.in_(BROKER)).group_by(Portfolio.id, BrokerLink.id)
        .order_by(func.max(Fill.created_at).desc()))
    per_id = {}
    for p, b in [*righe, *passati]:
        per_id.setdefault(p.id, (p, b))
    return sorted(per_id.values(), key=lambda x: (x[1].kind, x[0].name))


async def primo_anno(session: AsyncSession, portfolio_id: UUID) -> int | None:
    primo = await session.scalar(
        select(func.min(Fill.created_at)).join(Order, Order.id == Fill.order_id)
        .outerjoin(BrokerLink, BrokerLink.id == Order.broker_link_id).where(Fill.portfolio_id == portfolio_id, _VERO))
    return primo.year if primo else None


async def _commissioni(session: AsyncSession, pid: UUID, stornati, altre: set[UUID]) -> list[Commissione]:
    """`altre`: gli eseguiti lasciati fuori, con le loro commissioni."""
    righe = await session.execute(
        select(Journal.reason, Journal.fill_id, Journal.created_at, func.sum(JournalLine.quantity))
        .join(JournalLine, JournalLine.journal_id == Journal.id).join(Account, Account.id == JournalLine.account_id)
        .where(Journal.type == JournalType.FEE, Account.portfolio_id == pid, Account.kind == AccountKind.cash,
               Account.asset == "USD", Journal.id.not_in(stornati))
        .group_by(Journal.id).order_by(Journal.seq))
    out = []
    for motivo, fill_id, _, importo in righe:
        if fill_id in altre:
            continue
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


async def _confronto(session: AsyncSession, pid: UUID, link: BrokerLink, collegato: bool, foto: dict, operazioni: list[Operazione],
                     ) -> tuple[dict[str, Decimal] | None, datetime | None, str, list[str]]:
    """Le quantità del broker all'ultimo confronto riuscito e la sua ora. Una riga di `reconciliations` nasce solo se
    qualcosa cambia, o ogni ora: l'ora vera è `reconciled_at`. Le posizioni sono di adesso: si tolgono le operazioni dopo."""
    ultima = await session.scalar(
        select(Reconciliation).where(Reconciliation.portfolio_id == pid, Reconciliation.broker_link_id == link.id)
        .order_by(Reconciliation.ts.desc()).limit(1))
    if ultima is None:
        return None, None, "ok", []
    quando = ultima.ts  # un conto non più collegato non ha altri confronti
    if collegato:
        try:
            quando = datetime.fromisoformat(foto[RECONCILED_AT_KEY])
        except (KeyError, TypeError, ValueError):
            return None, None, "ok", []
    quantita = defaultdict(Decimal)
    for s, q in await session.execute(select(Position.symbol, Position.qty).where(Position.portfolio_id == pid)):
        quantita[s] = q
    for o in operazioni:
        if o.ts > quando:
            quantita[o.symbol] -= o.q if o.lato == "buy" else -o.q
    esito, in_corso, diverse = "ok", [], False
    for d in ultima.diffs or []:
        if "symbol" not in d:
            if "cash" not in d:  # per esempio «conto cambiato»
                esito = "non riuscito"
        elif d.get("broker") is not None and "explained" not in d:
            quantita[d["symbol"]], diverse = Decimal(str(d["broker"])), True
        else:
            in_corso.append(d["symbol"])
    if not ultima.ok and not diverse and not any("cash" in d for d in ultima.diffs or []):
        esito = "non riuscito"
    return {s: q for s, q in quantita.items() if q}, quando, esito, in_corso


async def raccogli(session: AsyncSession, portafoglio: Portfolio, link: BrokerLink, giorni_prezzo: list[date]) -> Registro:
    pid, broker = portafoglio.id, BROKER[link.kind]
    fuso = FUSI[broker]
    righe = (await session.execute(
        select(Fill, Instrument, Order.broker_link_id, _VERO.label("vero")).join(Instrument, Instrument.symbol == Fill.symbol)
        .join(Order, Order.id == Fill.order_id).outerjoin(BrokerLink, BrokerLink.id == Order.broker_link_id)
        .where(Fill.portfolio_id == pid).order_by(Fill.created_at, Fill.id))).all()
    operazioni, titoli, anomalie, altre, simulate = [], {}, [], set(), 0
    for f, i, conto, vero in righe:
        ts = f.created_at.astimezone(fuso)
        if not vero:
            simulate += 1
        elif conto != link.id:
            anomalie.append((ts.date(), f"Operazione del {ts:%d/%m/%Y} su un altro conto, o senza il conto: da controllare a mano.", True))
        if not vero or conto != link.id:
            altre.add(f.id)
            continue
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
    correzioni = []
    speciali = await session.execute(
        select(Journal.type, Journal.created_at, Journal.reason, JournalLine.quantity)
        .join(JournalLine, JournalLine.journal_id == Journal.id)
        .join(Account, Account.id == JournalLine.account_id)
        .where(Account.portfolio_id == pid, Account.kind == AccountKind.cash, Journal.type == JournalType.DEPOSIT,
               Journal.reason.startswith(CORRECTION_PREFIX)).order_by(Journal.seq))
    for _, quando, motivo, quanto in speciali:
        correzioni.append((quando.astimezone(fuso).date(), quanto, motivo or ""))
    strani = await session.execute(
        select(Journal.type, func.coalesce(Fill.created_at, Journal.created_at), Fill.id, Journal.id.in_(stornati))
        .outerjoin(Fill, Fill.journal_id == Journal.id).where(
            or_(Journal.id.in_(del_conto), Fill.portfolio_id == pid),
            or_(Journal.type.in_(_ANOMALIE), (Journal.type == JournalType.TRADE) & Journal.id.in_(stornati)))
        .order_by(Journal.seq))
    for tipo, quando, fill_id, stornato in strani:
        giorno = quando.astimezone(fuso).date()
        if fill_id in altre or not operazioni or giorno < operazioni[0].giorno:
            continue  # di quando il portafoglio era simulato
        cosa, tocca = ("operazione stornata nel registro", True) if stornato and fill_id else _ANOMALIE[tipo]
        anomalie.append((giorno, f"{cosa[0].upper()}{cosa[1:]} del {giorno:%d/%m/%Y}: da controllare a mano.", tocca))

    foto = link.last_account_snapshot if isinstance(link.last_account_snapshot, dict) else {}
    cassa = foto.get("cash_available")
    if foto.get("currency") != "USD":
        cassa = None
    altri = await session.scalar(
        select(func.count()).select_from(Portfolio).where(Portfolio.id != pid, or_(
            Portfolio.broker_link_id == link.id, Portfolio.id.in_(
                select(Order.portfolio_id).join(Fill, Fill.order_id == Order.id).where(Order.broker_link_id == link.id)))))
    if altri:
        versamenti = movimenti = cassa = None
        anomalie.append((operazioni[0].giorno if operazioni else date.min, ("Il conto del broker è usato da più portafogli: "
                         "versamenti, dividendi e cassa sono dell'intero conto e non si possono dividere."), False))
    quantita, quantita_il, confronto, in_corso = await _confronto(
        session, pid, link, portafoglio.broker_link_id == link.id, foto, operazioni)
    return Registro(
        id=str(pid), broker=broker, persona=persona_di(link.name), operazioni=operazioni,
        commissioni=await _commissioni(session, pid, stornati, altre), versamenti=versamenti, movimenti=movimenti, titoli=titoli,
        prezzi=await _prezzi(session, {o.symbol for o in operazioni}, giorni_prezzo),
        cassa_broker=Decimal(str(cassa)) if cassa is not None else None,
        letto_il=link.last_snapshot_at.astimezone(fuso) if link.last_snapshot_at else None, quantita_broker=quantita,
        quantita_il=quantita_il.astimezone(fuso) if quantita_il else None, correzioni=correzioni, anomalie=anomalie,
        confronto=confronto, in_corso=in_corso, simulate=simulate)
