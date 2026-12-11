"""Money moving on the real accounts (spec 2026-12-10-movimenti-soldi-conti-reali-design.md,
Matteo's decisions of 10/12: «avviso + registro automatico», and the panel).

`watch_cash_movements` (scheduler, every CASH_MOVEMENT_INTERVAL_S) walks the enabled
real-money links (`WATCHED_KINDS`, `live_state` set; paper and demo links never), each
read through its live gate (`make_live_client`) with the adapter's client wrapped in the
reconciliation's ReadOnlyHttp: nothing but a read leaves, no transaction open meanwhile.
Every movement seen is a `CashMovement` row, inserted once per (link, broker id): the
insert is the claim, in the same transaction as its journal and its alert, so a movement
is processed once whatever the restarts.

Alpaca (`cash_activities`: CSD, CSW, JNLC, ACATC, INT, INTNRA, INTTW, DIV, DIVNRA, DIVFEE,
CGD of the last LOOKBACK_DAYS):

- `abbinato`: a journal already in the ledger stands for it (a portal entry, the initial
  deposit, a dividend of the corporate module before the link): same family (capital:
  DEPOSIT for money in, WITHDRAWAL for money out; INT*: INTEREST; DIV* and CGD:
  DIVIDEND), on a portfolio linked to the link, with a cash line in the activity's
  currency equal to its signed amount, dated (New York) within MATCH_WINDOW_DAYS of it,
  not reversed, not written by this job and not already standing for another movement
  (`cash_movements.journal_id` is unique). Nothing is booked;
- `registrato`: booked on the link's only portfolio not archived (`book_movement`):
  capital as DEPOSIT / WITHDRAWAL (portfolios.service, a capital flow: the returns are
  not touched), interest as INTEREST (contra system_interest), dividends as DIVIDEND
  (contra system_equity, as corporate.actions); a negative one (a withholding) takes the
  cash out;
- `da_registrare` (the note says why; the panel's «Registra» books it): the automatic
  booking switched off, no single portfolio, a debit the cash does not cover, an
  archived portfolio;
- `solo_avviso`: an amount finer than the currency's smallest unit, or a currency the
  ledger cannot hold: never booked here.

Each one sends a loud alert (`MONEY_HEAD`, `telegram.outbox.LOUD_LIVE_HEADS`: it rings in
the quiet hours too), category live (never stale-skipped), unless the panel's «Avvisi
Telegram» is off (`SETTINGS_KEY`).

First run of a link (`CashMovementWatch.seeded_at` empty): the activities of the last
SEED_LOOKBACK_DAYS become rows without alerts (`abbinato` when matched, `da_registrare`
otherwise: nothing is booked), and the ones not found in the ledger are listed in ONE
silent message for Matteo to check.

eToro (no list of movements): `gap` = the account's credit − our cash of the link in the
account currency. The first read sets the baseline; when that first gap is already beyond
the tolerance, ONE silent message says so (never booked: the panel's outcome reads
«differenza iniziale non spiegata X» while such a baseline stands). After the CLI
`etoro-cash-to-usd --apply` (baseline cleared, outcome REBASE_PENDING, kept across read
errors) the next read fixes the new baseline silently (outcome REBASED). A gap away from the baseline by more
than the live reconciliation's tolerance (+ 1 % of our cash in other currencies), with
no order of the link open at the broker and no broker fill on it in the last
BUSY_WINDOW, is kept as pending; found again at the next pass, it becomes a
`da_registrare` row (kind UNEXPLAINED, category `non_spiegato`, broker id
`etoro:<read time>`) and the alert «movimento di cassa non spiegato» goes (loud) with the
amount and the portal path; the gap becomes the baseline. Never booked here (the amount
is deduced). A gap back within the tolerance becomes the baseline.

Every read records `last_read_at` and `last_outcome` (the panel). A read failure is told
once (one silent message; `error_since`, `last_error`), cleared at the next good read; a
link's failure never stops the others.

Every movement told (not the first run's) is also told to the agents as one `cash.movement`
event, and a change of 10 % or more of the account opens the CEO's Paperclip issue after the
pass (brokers.cash_movement_agents, spec point 5).

The deposit guard (brokers.live.deposit) protects the other order: once an activity is
booked, the same deposit registered by hand on the portal finds the broker cash already
counted and is refused.
"""

import contextlib
import logging
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.brokers.base import BrokerAdapter, BrokerCashActivity
from smtrading.brokers.live.models import CashMovement, CashMovementWatch
from smtrading.brokers.models import BrokerLink
from smtrading.brokers.service import get_adapter
from smtrading.common.money import quantize_money
from smtrading.engine.models import OPEN_STATUSES, Fill, Order
from smtrading.engine.quotesource import QuoteSource
from smtrading.ledger.models import (
    Account,
    AccountBalance,
    AccountKind,
    Journal,
    JournalLine,
    JournalType,
)
from smtrading.ledger.service import LineSpec, get_balance, get_or_create_account, post_journal
from smtrading.portfolios.locks import lock_portfolio
from smtrading.portfolios.models import Portfolio, PortfolioStatus
from smtrading.risk.models import AppSetting
from smtrading.telegram.outbox import LIVE_CATEGORY, enqueue
from smtrading.telegram.render import MAX_LEN, utf16_len

log = logging.getLogger("smtrading.brokers.cash_movements")

AUTHOR = "cash_movement"
SOURCE = "system:sync"
CASH_MOVEMENT_INTERVAL_S = 300
LOOKBACK_DAYS = 30
SEED_LOOKBACK_DAYS = 365
MATCH_WINDOW_DAYS = 10
BUSY_WINDOW = timedelta(minutes=5)
WATCHED_KINDS = ("alpaca_live", "etoro_live")
MONEY_HEAD = "💶 MOVIMENTO DI SOLDI"
MARKET_TZ = ZoneInfo("America/New_York")
SETTINGS_KEY = "cash_movements"  # app_settings: {"alerts", "auto_book", "ceo": bool}
UNEXPLAINED = "UNEXPLAINED"  # the kind of an eToro unexplained cash change

CAPITAL = frozenset({"CSD", "CSW", "JNLC", "ACATC"})
INTEREST = frozenset({"INT", "INTNRA", "INTTW"})
DIVIDEND = frozenset({"DIV", "DIVNRA", "DIVFEE", "CGD"})
LABELS = {
    "CSD": "Versamento", "CSW": "Prelievo", "JNLC": "Giroconto di contanti",
    "ACATC": "Trasferimento ACATS di contanti", "INT": "Interessi",
    "INTNRA": "Ritenuta sugli interessi (NRA)", "INTTW": "Ritenuta sugli interessi (TEFRA)",
    "DIV": "Dividendo", "DIVNRA": "Ritenuta sul dividendo (NRA)",
    "DIVFEE": "Spesa sul dividendo", "CGD": "Distribuzione di plusvalenze",
}
BOOKED_AS = {JournalType.DEPOSIT: "versamento", JournalType.WITHDRAWAL: "prelievo",
             JournalType.INTEREST: "interessi", JournalType.DIVIDEND: "dividendo"}


# --- text -------------------------------------------------------------------------------


def money(amount: Decimal, ccy: str, *, sign: bool = True) -> str:
    """+1.234,56 USD (Italian separators, two decimals at least)."""
    q = amount.quantize(Decimal("0.01")) if amount == amount.quantize(Decimal("0.01")) \
        else amount.normalize()
    text = f"{abs(q):,f}".replace(",", "§").replace(".", ",").replace("§", ".")
    prefix = ("+" if amount > 0 else "−" if amount < 0 else "") if sign else (
        "−" if amount < 0 else "")
    return f"{prefix}{text} {ccy}"


def portal_hint(portfolio: tuple[UUID, str] | None, *, deposit: bool) -> str:
    what = "Deposita" if deposit else "Preleva"
    if portfolio is None:
        return f"Per registrarlo: portale → Portafogli → il portafoglio del conto → {what}."
    pid, name = portfolio
    return f"Per registrarlo: portale → Portafogli → «{name}» → {what} (/portafogli/{pid})."


def _fit(text: str) -> str:
    while utf16_len(text) > MAX_LEN:
        text = text[: len(text) - 200].rsplit("\n", 1)[0] + "\n…"
    return text


async def _send(session: AsyncSession, text: str, *, level: str = "warning",
                category: str = LIVE_CATEGORY) -> None:
    await enqueue(session, source=SOURCE, category=category, level=level, text=_fit(text))


# --- settings ---------------------------------------------------------------------------


async def load_settings(session: AsyncSession) -> dict[str, bool]:
    """The panel's switches, all on unless set off: `alerts` (Telegram), `auto_book`,
    `ceo` («Avvisa il CEO»: the Paperclip issue of a 10 % change, cash_movement_agents)."""
    row = await session.get(AppSetting, SETTINGS_KEY)
    value = row.value if row is not None and isinstance(row.value, dict) else {}
    return {"alerts": value.get("alerts") is not False,
            "auto_book": value.get("auto_book") is not False,
            "ceo": value.get("ceo") is not False}


async def save_settings(session: AsyncSession, **changes: bool) -> dict[str, bool]:
    current = await load_settings(session)
    current.update({k: bool(v) for k, v in changes.items() if v is not None})
    await session.execute(insert(AppSetting).values(key=SETTINGS_KEY, value=current)
                          .on_conflict_do_update(index_elements=[AppSetting.key],
                                                 set_={"value": current}))
    return current


# --- ledger -----------------------------------------------------------------------------


def journal_type(kind: str, amount: Decimal) -> JournalType | None:
    if kind in CAPITAL or kind == UNEXPLAINED:
        return JournalType.DEPOSIT if amount > 0 else JournalType.WITHDRAWAL
    if kind in INTEREST:
        return JournalType.INTEREST
    if kind in DIVIDEND:
        return JournalType.DIVIDEND
    return None


def category_of(kind: str, amount: Decimal) -> str:
    if kind == UNEXPLAINED:
        return "non_spiegato"
    if kind in INTEREST:
        return "interessi"
    if kind in DIVIDEND:
        return "dividendo"
    return "versamento" if amount > 0 else "prelievo"


async def linked_portfolios(session: AsyncSession, link_id: UUID
                            ) -> list[tuple[UUID, str, bool]]:
    """(id, name, archived) of the portfolios linked to the link."""
    rows = await session.execute(
        select(Portfolio.id, Portfolio.name, Portfolio.status)
        .where(Portfolio.broker_link_id == link_id).order_by(Portfolio.name))
    return [(pid, name, status == PortfolioStatus.archived) for pid, name, status in rows]


async def find_match(session: AsyncSession, portfolio_ids: list[UUID],
                     act: BrokerCashActivity, jtype: JournalType) -> UUID | None:
    """A journal already in the ledger that stands for `act` (module docstring); None."""
    if not portfolio_ids:
        return None
    window = timedelta(days=MATCH_WINDOW_DAYS)
    start = datetime.combine(act.day - window, datetime.min.time(), MARKET_TZ)
    end = datetime.combine(act.day + window + timedelta(days=1), datetime.min.time(),
                           MARKET_TZ)
    reversed_ids = select(Journal.reversed_journal_id).where(
        Journal.reversed_journal_id.is_not(None))
    taken = select(CashMovement.journal_id).where(CashMovement.journal_id.is_not(None))
    return await session.scalar(
        select(Journal.id)
        .join(JournalLine, JournalLine.journal_id == Journal.id)
        .join(Account, Account.id == JournalLine.account_id)
        .where(Journal.type == jtype, Account.portfolio_id.in_(portfolio_ids),
               Account.kind == AccountKind.cash, Account.asset == act.currency,
               JournalLine.quantity == act.amount,
               Journal.created_at >= start, Journal.created_at < end,
               Journal.id.not_in(reversed_ids), Journal.id.not_in(taken),
               or_(Journal.author_id.is_(None), Journal.author_id != AUTHOR))
        .order_by(Journal.created_at, Journal.id).limit(1))


class NotBooked(Exception):
    """Why a movement was not booked; `final`: it never can be (solo_avviso)."""

    def __init__(self, reason: str, *, final: bool = False) -> None:
        super().__init__(reason)
        self.reason = reason
        self.final = final


async def book_movement(session: AsyncSession, movement: CashMovement, portfolio_id: UUID,
                        *, author_type: str, author_id: str | None,
                        link_name: str) -> Journal:
    """Books `movement` on the portfolio in the session's transaction (the caller
    commits): capital and eToro through portfolios.service deposit / withdraw, interest
    and dividends as INTEREST / DIVIDEND. Sets the row's journal and portfolio (not its
    status). NotBooked when it cannot."""
    from smtrading.portfolios.service import deposit, withdraw  # (circular import)

    jtype = journal_type(movement.kind, movement.amount)
    if jtype is None:
        raise NotBooked(f"tipo {movement.kind} non gestito", final=True)
    ccy = movement.currency
    try:
        amount = quantize_money(movement.amount, ccy)
    except (InvalidOperation, ValueError):
        raise NotBooked(f"valuta {ccy} non gestita", final=True) from None
    if amount != movement.amount or amount == 0:
        raise NotBooked("importo con più decimali della valuta", final=True)
    portfolio = await lock_portfolio(session, portfolio_id)
    if portfolio.broker_link_id != movement.link_id:
        raise NotBooked(f"il portafoglio «{portfolio.name}» non è collegato a questo conto")
    if portfolio.status == PortfolioStatus.archived:
        raise NotBooked(f"il portafoglio «{portfolio.name}» è archiviato")
    cash = await get_or_create_account(session, portfolio_id=portfolio_id, asset=ccy,
                                       kind=AccountKind.cash)
    if amount < 0 and await get_balance(session, cash.id) < -amount:
        raise NotBooked(f"la cassa in {ccy} di «{portfolio.name}» non copre "
                        f"{money(-amount, ccy, sign=False)}")
    label = "Movimento di cassa non spiegato" if movement.kind == UNEXPLAINED else \
        LABELS.get(movement.kind, movement.kind)
    reason = (f"{label} {link_name} {movement.kind} {movement.day.isoformat()} "
              f"[{movement.broker_id}]")
    if jtype == JournalType.DEPOSIT:
        journal = await deposit(session, portfolio_id, amount, ccy, author_id=author_id,
                                author_type=author_type, reason=reason, activity=False)
    elif jtype == JournalType.WITHDRAWAL:
        journal = await withdraw(session, portfolio_id, -amount, ccy, author_id=author_id,
                                 author_type=author_type, reason=reason, activity=False)
    else:
        contra = (AccountKind.system_interest if jtype == JournalType.INTEREST
                  else AccountKind.system_equity)
        other = await get_or_create_account(session, portfolio_id=None, asset=ccy,
                                            kind=contra)
        journal = await post_journal(session, type=jtype,
                                     lines=[LineSpec(cash.id, amount),
                                            LineSpec(other.id, amount.copy_negate())],
                                     author_type=author_type, author_id=author_id,
                                     reason=reason)
    movement.journal_id, movement.portfolio_id = journal.id, portfolio_id
    return journal


async def _claim(session: AsyncSession, link_id: UUID, broker_id: str, kind: str,
                 day: date, amount: Decimal, currency: str, symbol: str | None
                 ) -> CashMovement | None:
    """The movement's new row (status da_registrare for now); None: seen before."""
    new_id = await session.scalar(
        insert(CashMovement).values(
            link_id=link_id, broker_id=broker_id, kind=kind,
            category=category_of(kind, amount), day=day, amount=amount,
            currency=currency, symbol=symbol, status="da_registrare")
        .on_conflict_do_nothing(constraint="uq_cash_movements_link_broker_id")
        .returning(CashMovement.id))
    return None if new_id is None else await session.get(CashMovement, new_id)


def _head(act: BrokerCashActivity) -> str:
    label = LABELS.get(act.kind, act.kind)
    sym = f" {act.symbol}" if act.symbol else ""
    return f"{MONEY_HEAD} · {label}{sym} {money(act.amount, act.currency)}"


async def process_activity(session: AsyncSession, link_id: UUID, link_name: str,
                           act: BrokerCashActivity, *, seeding: bool = False,
                           settings: dict[str, bool] | None = None,
                           qs: QuoteSource | None = None) -> str:
    """One activity in the session's transaction (the caller commits): "seen" (claimed
    before) or the new row's status. With `seeding` nothing is booked or told. With `qs`
    the agents are told too (cash_movement_agents)."""
    row = await _claim(session, link_id, act.id, act.kind, act.day, act.amount,
                       act.currency, act.symbol)
    if row is None:
        return "seen"
    settings = settings or await load_settings(session)
    linked = await linked_portfolios(session, link_id)
    jtype = journal_type(act.kind, act.amount)
    matched = (await find_match(session, [p[0] for p in linked], act, jtype)
               if jtype is not None else None)
    if matched is not None:
        row.status, row.journal_id = "abbinato", matched
        row.portfolio_id = await session.scalar(
            select(Account.portfolio_id).join(JournalLine, JournalLine.account_id == Account.id)
            .where(JournalLine.journal_id == matched, Account.kind == AccountKind.cash)
            .limit(1))
    if seeding:
        if matched is None:
            row.note = "movimento passato non trovato nel registro (prima lettura)"
        await session.flush()
        return row.status
    lines = [_head(act), f"Conto: «{link_name}» · {act.day:%d/%m/%Y}"]
    targets = [p for p in linked if not p[2]]
    if matched is not None:
        lines.append("✅ Già nel registro (registrato prima): nessuna nuova scrittura.")
    elif not settings["auto_book"]:
        row.note = "registrazione automatica spenta"
        lines.append("📝 Registrazione automatica spenta: da registrare dal pannello "
                     "«Movimenti dei conti reali».")
    else:
        try:
            if len(targets) != 1:
                raise NotBooked("nessun portafoglio collegato al conto" if not targets else
                                "più portafogli collegati al conto: scegli tu dove registrarlo")
            await book_movement(session, row, targets[0][0], author_type="system",
                                author_id=AUTHOR, link_name=link_name)
            row.status = "registrato"
            lines.append(f"Portafoglio: «{targets[0][1]}»")
            lines.append(f"✅ Registrato da solo come {BOOKED_AS[jtype]}.")
        except NotBooked as e:
            row.status = "solo_avviso" if e.final else "da_registrare"
            row.note = e.reason
            lines.append(f"⚠️ Non registrato: {e.reason}.")
            if not e.final:
                lines.append(portal_hint(
                    (targets[0][0], targets[0][1]) if len(targets) == 1 else None,
                    deposit=act.amount > 0))
            log.warning("cash activity %s of %s not booked: %s", act.id, link_name, e.reason)
    if settings["alerts"]:
        await _send(session, "\n".join(lines))
    await session.flush()
    if qs is not None:
        from smtrading.brokers.cash_movement_agents import adopt_event, tell_agents

        if not (matched is not None and await adopt_event(session, row, settings)):
            await tell_agents(session, qs, row, booked=row.status in ("registrato", "abbinato"),
                              source="broker", settings=settings)
    return row.status


async def is_real(session: AsyncSession, portfolio: Portfolio) -> bool:
    """The portfolio is on a real-money link (its money moves are told: points 3 and 5)."""
    if portfolio.broker_link_id is None:
        return False
    link = await session.get(BrokerLink, portfolio.broker_link_id)
    return link is not None and link.live_state is not None


async def alert_portal_move(session: AsyncSession, portfolio: Portfolio, amount: Decimal,
                            currency: str, *, deposit: bool, journal: Journal | None = None,
                            qs: QuoteSource | None = None, author: str | None = None) -> bool:
    """The loud alert of a deposit or withdrawal registered by hand on the portal on a
    portfolio linked to a real-money link (spec point 3), in the caller's transaction;
    False (nothing sent) for any other portfolio or with the alerts switched off. With
    `journal` and `qs` the agents are told too, alerts on or off (point 5)."""
    if not await is_real(session, portfolio):
        return False
    link = await session.get(BrokerLink, portfolio.broker_link_id)
    signed = amount if deposit else -amount
    if journal is not None and qs is not None:
        from smtrading.brokers.cash_movement_agents import tell_portal_move

        await tell_portal_move(session, qs, portfolio, journal, signed, currency,
                               author=author)
    if not (await load_settings(session))["alerts"]:
        return False
    what = "Versamento" if deposit else "Prelievo"
    await _send(session, "\n".join([
        f"{MONEY_HEAD} · {what} registrato dal portale {money(signed, currency)}",
        f"Portafoglio: «{portfolio.name}» · conto «{link.name}»",
        "Registrato a mano nel nostro registro: nessun movimento al broker."]))
    return True


# --- state ------------------------------------------------------------------------------


async def _watch(session: AsyncSession, link_id: UUID) -> CashMovementWatch:
    """The link's state row, locked (created when missing)."""
    await session.execute(insert(CashMovementWatch).values(link_id=link_id)
                          .on_conflict_do_nothing())
    return await session.scalar(select(CashMovementWatch)
                                .where(CashMovementWatch.link_id == link_id)
                                .with_for_update().execution_options(populate_existing=True))


def _short_error(err: Exception) -> str:
    text = " ".join(str(err).split()) or type(err).__name__
    return text[:300]


async def _read_failed(sm: async_sessionmaker[AsyncSession], link_id: UUID, name: str,
                       err: Exception, now: datetime) -> None:
    log.warning("cash movements of link %s not read: %s", link_id, err)
    async with sm() as session:
        watch = await _watch(session, link_id)
        watch.last_read_at = now
        if watch.last_outcome != REBASE_PENDING:  # the reset waits for a good read
            watch.last_outcome = "errore"
        watch.last_error = _short_error(err)
        if watch.error_since is None:
            watch.error_since = now
            await _send(session, (
                f"⚠️ Movimenti di soldi: non riesco a controllare il conto «{name}». Riprovo "
                f"ogni {CASH_MOVEMENT_INTERVAL_S // 60} minuti; il resto continua. Non lo "
                "ripeto finché la lettura non torna."), category="system")
        await session.commit()


def _read_ok(watch: CashMovementWatch, name: str, now: datetime, outcome: str) -> None:
    if watch.error_since is not None:
        log.info("cash movements of %s readable again", name)
    watch.error_since = None
    watch.last_read_at, watch.last_outcome, watch.last_error = now, outcome[:200], None


# --- reading ----------------------------------------------------------------------------


@contextlib.asynccontextmanager
async def read_only_adapter(sm: async_sessionmaker[AsyncSession], link_id: UUID,
                            live_http_factory: Callable | None):
    """The link's adapter on its live gate, every request but a read refused."""
    from smtrading.brokers.live.gate import make_live_client
    from smtrading.reconciliation.service import ReadOnlyHttp  # (circular import)

    async with contextlib.AsyncExitStack() as stack:
        client = await stack.enter_async_context(
            live_http_factory(link_id) if live_http_factory is not None
            else make_live_client(sm, link_id))
        async with sm() as session:
            adapter: BrokerAdapter = await get_adapter(session, link_id, client,
                                                       sessionmaker=sm)
            await session.commit()
        adapter.http = ReadOnlyHttp(adapter.http)
        yield adapter


def _outcome(new: int) -> str:
    return "ok, nessun movimento nuovo" if not new else (
        "ok, 1 movimento nuovo" if new == 1 else f"ok, {new} movimenti nuovi")


async def _alpaca(sm: async_sessionmaker[AsyncSession], qs: QuoteSource, link_id: UUID,
                  name: str, adapter: BrokerAdapter, today: date, now: datetime) -> int:
    async with sm() as session:
        seeded = (await _watch(session, link_id)).seeded_at is not None
        await session.commit()
    days = LOOKBACK_DAYS if seeded else SEED_LOOKBACK_DAYS
    acts = await adapter.cash_activities(today - timedelta(days=days))
    if acts is None:
        return 0
    if not seeded:
        return await _seed(sm, link_id, name, acts, now)
    booked = new = 0
    for act in acts:
        try:
            async with sm() as session:
                outcome = await process_activity(session, link_id, name, act, qs=qs)
                await session.commit()
            booked += outcome == "registrato"
            if outcome != "seen":
                new += 1
                log.info("cash activity %s of %s: %s", act.id, name, outcome)
        except Exception:
            log.exception("cash activity %s of %s not processed", act.id, name)
    async with sm() as session:
        _read_ok(await _watch(session, link_id), name, now, _outcome(new))
        await session.commit()
    return booked


async def _seed(sm: async_sessionmaker[AsyncSession], link_id: UUID, name: str,
                acts: list[BrokerCashActivity], now: datetime) -> int:
    """First run: every past activity a row, no alert, nothing booked, one summary."""
    async with sm() as session:
        watch = await _watch(session, link_id)
        if watch.seeded_at is not None:  # another pass got there first
            await session.commit()
            return 0
        settings = await load_settings(session)
        missing: list[BrokerCashActivity] = []
        known = 0
        for act in acts:
            outcome = await process_activity(session, link_id, name, act, seeding=True,
                                             settings=settings)
            if outcome == "da_registrare":
                missing.append(act)
            elif outcome == "abbinato":
                known += 1
        if acts and settings["alerts"]:
            lines = [f"💶 Conto «{name}»: controllo dei movimenti di soldi attivo.",
                     f"Movimenti passati letti: {len(acts)}; già nel registro: {known}."]
            if missing:
                lines.append("Non trovati nel registro (non li registro da solo: "
                             "controllali tu nel pannello «Movimenti dei conti reali»):")
                lines += [f"• {a.day:%d/%m/%Y} {LABELS.get(a.kind, a.kind)}"
                          f"{' ' + a.symbol if a.symbol else ''} "
                          f"{money(a.amount, a.currency)}" for a in missing]
            await _send(session, "\n".join(lines), level="info")
        watch.seeded_at = now
        _read_ok(watch, name, now, f"prima lettura: {len(acts)} movimenti passati")
        await session.commit()
    log.info("cash movements of %s: first run, %s past activities (%s not in the ledger)",
             name, len(acts), len(missing))
    return 0


async def _our_cash(session: AsyncSession, qs: QuoteSource, link_id: UUID, ccy: str
                    ) -> tuple[Decimal, Decimal]:
    """(our cash of the link in `ccy`, the part of it held in other currencies)."""
    rows = (await session.execute(
        select(Account.asset, func.sum(AccountBalance.balance))
        .join(AccountBalance, AccountBalance.account_id == Account.id)
        .join(Portfolio, Portfolio.id == Account.portfolio_id)
        .where(Portfolio.broker_link_id == link_id, Account.kind == AccountKind.cash)
        .group_by(Account.asset))).all()
    total = foreign = Decimal(0)
    for asset, balance in rows:
        if asset == ccy:
            total += balance
        else:
            converted = balance * await qs.get_fx_rate(asset, ccy)
            total += converted
            foreign += abs(converted)
    return total, foreign


async def _busy(session: AsyncSession, link_id: UUID) -> bool:
    """An order of the link open at the broker, or a broker fill on it just now."""
    open_order = await session.scalar(
        select(Order.id).where(Order.broker_link_id == link_id,
                               Order.status.in_(OPEN_STATUSES),
                               or_(Order.broker_order_id.is_not(None),
                                   Order.broker_sent_at.is_not(None))).limit(1))
    if open_order is not None:
        return True
    recent = await session.scalar(
        select(Fill.id).join(Order, Order.id == Fill.order_id)
        .where(Order.broker_link_id == link_id,
               Fill.created_at > func.now() - BUSY_WINDOW).limit(1))
    return recent is not None


# set by account_cash.convert_cash_to_account with the baseline cleared: the next read
# fixes the new reference silently (no first-read message), outcome REBASED
REBASE_PENDING = "riferimento da rifissare dopo la correzione"
REBASED = "riferimento rifissato dopo la correzione"


def _initial_gap(gap: Decimal, ccy: str) -> str:
    """The panel's outcome while the difference of the first read stands."""
    return f"differenza iniziale non spiegata {money(quantize_money(gap, ccy), ccy)}"


def _initial_gap_text(name: str, gap: Decimal, ccy: str) -> str:
    """The one message of a first read whose cash differs beyond the tolerance (silent, as
    the Alpaca first run's summary)."""
    amount = money(quantize_money(gap, ccy), ccy)
    more = "più" if gap > 0 else "meno"
    return "\n".join([
        (f"💶 Conto «{name}» (eToro): al primo controllo la cassa di eToro è diversa da "
        f"quella di SMTrading di {amount} (eToro ha {more} contanti del registro)."),
        ("Non la registro da solo: la tengo come riferimento e da qui segnalo solo i "
         "movimenti nuovi. Controllala nel pannello «Movimenti dei conti reali»."),
    ])


async def _etoro(sm: async_sessionmaker[AsyncSession], qs: QuoteSource, link_id: UUID,
                 name: str, adapter: BrokerAdapter, now: datetime) -> None:
    from smtrading.brokers.live.reconcile import FX_BAND_PCT, cash_tolerance

    snap = await adapter.get_account()
    ccy = str(snap.currency).upper()
    try:
        credit = Decimal(str((snap.raw or {}).get("credit")))
        if not credit.is_finite():
            raise InvalidOperation
    except (InvalidOperation, ValueError, TypeError):
        credit = snap.cash_available
    async with sm() as session:
        ours, foreign = await _our_cash(session, qs, link_id, ccy)
        eur = await qs.get_fx_rate("EUR", ccy) if ccy != "EUR" else Decimal(1)
        busy = await _busy(session, link_id)
        linked = [p for p in await linked_portfolios(session, link_id) if not p[2]]
        settings = await load_settings(session)
        watch = await _watch(session, link_id)
        gap = credit - ours
        tol = cash_tolerance(abs(ours), eur) + FX_BAND_PCT * foreign
        outcome = "ok, cassa spiegata"
        if watch.baseline_gap is None and watch.last_outcome == REBASE_PENDING:
            watch.baseline_gap, watch.pending_gap = gap, None
            outcome = REBASED
            log.info("eToro link %s: cash reference fixed again after the correction, "
                     "difference %s %s", name, quantize_money(gap, ccy), ccy)
        elif watch.baseline_gap is None:
            watch.baseline_gap, watch.pending_gap = gap, None
            outcome = "prima lettura: riferimento della cassa fissato"
            if abs(gap) > tol:
                outcome = _initial_gap(gap, ccy)
                log.warning("eToro link %s: first read, cash differs from ours by %s %s",
                            name, quantize_money(gap, ccy), ccy)
                if settings["alerts"]:
                    await _send(session, _initial_gap_text(name, gap, ccy), level="info")
        elif abs(gap - watch.baseline_gap) <= tol:
            watch.baseline_gap, watch.pending_gap = gap, None
            if abs(gap) > tol:  # the first read's difference is still there
                outcome = _initial_gap(gap, ccy)
        elif busy:
            watch.pending_gap = None  # a trade being synced: wait
            outcome = "ok, ordine in corso: controllo rimandato"
        elif watch.pending_gap is not None and abs(gap - watch.pending_gap) <= tol:
            delta = quantize_money(gap - watch.baseline_gap, ccy)
            row = await _claim(session, link_id, f"etoro:{now.isoformat()}", UNEXPLAINED,
                               now.astimezone(MARKET_TZ).date(), delta, ccy, None)
            outcome = f"movimento non spiegato {money(delta, ccy)}"
            if settings["alerts"]:
                label = "entrata" if delta > 0 else "uscita"
                only = (linked[0][0], linked[0][1]) if len(linked) == 1 else None
                await _send(session, "\n".join([
                    f"{MONEY_HEAD} · movimento di cassa non spiegato {money(delta, ccy)}",
                    (f"Conto: «{name}» (eToro): contanti in {label} che nessuna operazione o "
                    "commissione registrata spiega."),
                    ("Importo dedotto dalla cassa: non lo registro da solo (pannello "
                    "«Movimenti dei conti reali», «Registra»)."),
                    portal_hint(only, deposit=delta > 0)]))
            log.warning("eToro link %s: unexplained cash move %s %s", name, delta, ccy)
            if row is not None:
                from smtrading.brokers.cash_movement_agents import tell_agents

                await tell_agents(session, qs, row, booked=False, source="broker",
                                  settings=settings)
            watch.baseline_gap, watch.pending_gap = gap, None
        else:
            watch.pending_gap = gap
            outcome = "differenza di cassa: la ricontrollo alla prossima lettura"
        _read_ok(watch, name, now, outcome)
        await session.commit()


async def watch_cash_movements(sm: async_sessionmaker[AsyncSession], qs: QuoteSource, *,
                               now: datetime | None = None,
                               live_http_factory: Callable | None = None,
                               issues_factory: Callable | None = None) -> int:
    """Every enabled real-money link of WATCHED_KINDS once (module docstring), then the
    CEO's issues of the movements that changed an account by 10 % or more
    (cash_movement_agents.wake_ceo, `issues_factory`: the Paperclip writer); returns the
    journals booked. `live_http_factory(link_id)`: the live client (default
    make_live_client)."""
    now = (now or datetime.now(UTC)).astimezone(UTC)
    today = now.astimezone(MARKET_TZ).date()
    async with sm() as session:
        links = list((await session.execute(
            select(BrokerLink.id, BrokerLink.kind, BrokerLink.name)
            .where(BrokerLink.enabled.is_(True), BrokerLink.live_state.is_not(None),
                   BrokerLink.kind.in_(WATCHED_KINDS))
            .order_by(BrokerLink.name))).all())
    booked = 0
    for link_id, kind, name in links:
        try:
            async with read_only_adapter(sm, link_id, live_http_factory) as adapter:
                if kind == "etoro_live":
                    await _etoro(sm, qs, link_id, name, adapter, now)
                else:
                    booked += await _alpaca(sm, qs, link_id, name, adapter, today, now)
        except Exception as e:  # noqa: BLE001  (one link's failure never stops the others)
            try:
                await _read_failed(sm, link_id, name, e, now)
            except Exception:
                log.exception("cash movements of link %s: failure not recorded", link_id)
    try:
        from smtrading.brokers.cash_movement_agents import wake_ceo

        await wake_ceo(sm, issues_factory=issues_factory)
    except Exception:  # never stops the watcher
        log.exception("CEO issues of the money movements not opened")
    return booked
