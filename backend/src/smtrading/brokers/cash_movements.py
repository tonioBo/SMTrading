"""Money moving on the real accounts (spec 2026-12-10-movimenti-soldi-conti-reali-design.md,
Matteo's decision of 10/12: «avviso + registro automatico»).

`watch_cash_movements` (scheduler, every CASH_MOVEMENT_INTERVAL_S) walks the enabled
real-money links (`WATCHED_KINDS`, `live_state` set; paper and demo links never), each
read through its live gate (`make_live_client`) with the adapter's client wrapped in the
reconciliation's ReadOnlyHttp: nothing but a read leaves, no transaction open meanwhile.

Alpaca (`cash_activities`: CSD, CSW, JNLC, ACATC, INT, INTNRA, INTTW, DIV, DIVNRA, DIVFEE,
CGD of the last LOOKBACK_DAYS). Each activity is claimed in job_runs (`cash_movement /
<link>:<activity id>`) in the same transaction as its journal and its alert, so it is
processed once, whatever the restarts:

- matched: a journal already in the ledger stands for it (a portal entry, the initial
  deposit, a dividend of the corporate module before the link): same family (capital:
  DEPOSIT for money in, WITHDRAWAL for money out; INT*: INTEREST; DIV* and CGD:
  DIVIDEND), on a portfolio linked to the link, with a cash line in the activity's
  currency equal to its signed amount, dated (New York) within MATCH_WINDOW_DAYS of it,
  not reversed and not written by this job. The journal is claimed too (`cash_movement_
  journal / <journal id>`): it stands for one activity only. Nothing is booked;
- otherwise booked on the link's only portfolio not archived: capital as DEPOSIT /
  WITHDRAWAL (portfolios.service, a capital flow: the returns are not touched), interest
  as INTEREST (contra system_interest), dividends as DIVIDEND (contra system_equity, as
  corporate.actions); a negative one (a withholding) takes the cash out. Not booked (the
  alert says why, with the portal path to register it): no single portfolio, a debit the
  cash does not cover, an amount finer than the currency's cents;
- every one sends a loud alert (`MONEY_HEAD`, `telegram.outbox.LOUD_LIVE_HEADS`: it rings
  in the quiet hours too), category live (never stale-skipped).

First run of a link (`CashMovementWatch.seeded_at` empty): the activities of the last
SEED_LOOKBACK_DAYS are claimed without alerts, the journals they match claimed too, and
the ones not found in the ledger are listed in ONE silent message for Matteo to check;
nothing is booked.

eToro (no list of movements): `gap` = the account's credit − our cash of the link in the
account currency. The first read sets the baseline. A gap away from the baseline by more
than the live reconciliation's tolerance (+ 1 % of our cash in other currencies), with
no order of the link open at the broker and no broker fill on it in the last
BUSY_WINDOW, is kept as pending; found again at the next pass, the alert «movimento di
cassa non spiegato» goes (loud) with the amount and the portal path, and the gap becomes
the baseline. Nothing is booked (the amount is deduced). A gap back within the tolerance
becomes the baseline.

A read failure is told once (one silent message; `error_since`), cleared at the next good
read; a link's failure never stops the others.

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

from sqlalchemy import String, cast, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.brokers.base import BrokerAdapter, BrokerCashActivity
from smtrading.brokers.live.models import CashMovementWatch
from smtrading.brokers.models import BrokerLink
from smtrading.brokers.service import get_adapter
from smtrading.common.money import quantize_money
from smtrading.engine.models import OPEN_STATUSES, Fill, Order
from smtrading.engine.quotesource import QuoteSource
from smtrading.jobs.runs import run_job_once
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
from smtrading.risk.models import JobRun
from smtrading.telegram.outbox import LIVE_CATEGORY, enqueue
from smtrading.telegram.render import MAX_LEN, utf16_len

log = logging.getLogger("smtrading.brokers.cash_movements")

JOB = "cash_movement"
JOURNAL_JOB = "cash_movement_journal"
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


# --- ledger -----------------------------------------------------------------------------


def journal_type(act: BrokerCashActivity) -> JournalType | None:
    if act.kind in CAPITAL:
        return JournalType.DEPOSIT if act.amount > 0 else JournalType.WITHDRAWAL
    if act.kind in INTEREST:
        return JournalType.INTEREST
    if act.kind in DIVIDEND:
        return JournalType.DIVIDEND
    return None


async def _linked(session: AsyncSession, link_id: UUID) -> list[tuple[UUID, str, bool]]:
    """(id, name, archived) of the portfolios linked to the link."""
    rows = await session.execute(
        select(Portfolio.id, Portfolio.name, Portfolio.status)
        .where(Portfolio.broker_link_id == link_id).order_by(Portfolio.name))
    return [(pid, name, status == PortfolioStatus.archived) for pid, name, status in rows]


async def find_match(session: AsyncSession, portfolio_ids: list[UUID],
                     act: BrokerCashActivity, jtype: JournalType) -> UUID | None:
    """A journal already in the ledger for `act` (module docstring), claimed; None."""
    if not portfolio_ids:
        return None
    window = timedelta(days=MATCH_WINDOW_DAYS)
    start = datetime.combine(act.day - window, datetime.min.time(), MARKET_TZ)
    end = datetime.combine(act.day + window + timedelta(days=1), datetime.min.time(),
                           MARKET_TZ)
    reversed_ids = select(Journal.reversed_journal_id).where(
        Journal.reversed_journal_id.is_not(None))
    claimed = select(JobRun.key).where(JobRun.job == JOURNAL_JOB)
    ids = list(await session.scalars(
        select(Journal.id)
        .join(JournalLine, JournalLine.journal_id == Journal.id)
        .join(Account, Account.id == JournalLine.account_id)
        .where(Journal.type == jtype, Account.portfolio_id.in_(portfolio_ids),
               Account.kind == AccountKind.cash, Account.asset == act.currency,
               JournalLine.quantity == act.amount,
               Journal.created_at >= start, Journal.created_at < end,
               Journal.id.not_in(reversed_ids),
               or_(Journal.author_id.is_(None), Journal.author_id != AUTHOR),
               cast(Journal.id, String).not_in(claimed))
        .order_by(Journal.created_at, Journal.id)))
    for jid in ids:
        if await run_job_once(session, JOURNAL_JOB, str(jid)):
            return jid
    return None


async def _book(session: AsyncSession, pid: UUID, act: BrokerCashActivity,
                jtype: JournalType, link_name: str) -> str | None:
    """Books `act` on the portfolio; the reason it was not, else None."""
    from smtrading.portfolios.service import deposit, withdraw  # (circular import)

    portfolio = await lock_portfolio(session, pid)
    if portfolio.status == PortfolioStatus.archived:
        return f"il portafoglio «{portfolio.name}» è archiviato"
    try:
        amount = quantize_money(act.amount, act.currency)
    except (InvalidOperation, ValueError):
        return f"valuta {act.currency} non gestita"
    if amount != act.amount or amount == 0:
        return "importo con più decimali della valuta"
    cash = await get_or_create_account(session, portfolio_id=pid, asset=act.currency,
                                       kind=AccountKind.cash)
    if amount < 0 and await get_balance(session, cash.id) < -amount:
        return (f"la cassa in {act.currency} di «{portfolio.name}» non copre "
                f"{money(-amount, act.currency, sign=False)}")
    reason = (f"{LABELS.get(act.kind, act.kind)} {link_name} {act.kind} "
              f"{act.day.isoformat()} [{act.id}]")
    if jtype == JournalType.DEPOSIT:
        await deposit(session, pid, amount, act.currency, author_id=AUTHOR,
                      author_type="system", reason=reason)
    elif jtype == JournalType.WITHDRAWAL:
        await withdraw(session, pid, -amount, act.currency, author_id=AUTHOR,
                       author_type="system", reason=reason)
    else:
        contra = (AccountKind.system_interest if jtype == JournalType.INTEREST
                  else AccountKind.system_equity)
        other = await get_or_create_account(session, portfolio_id=None,
                                            asset=act.currency, kind=contra)
        await post_journal(session, type=jtype,
                           lines=[LineSpec(cash.id, amount),
                                  LineSpec(other.id, amount.copy_negate())],
                           author_type="system", author_id=AUTHOR, reason=reason)
    return None


def _head(act: BrokerCashActivity) -> str:
    label = LABELS.get(act.kind, act.kind)
    sym = f" {act.symbol}" if act.symbol else ""
    return f"{MONEY_HEAD} · {label}{sym} {money(act.amount, act.currency)}"


async def process_activity(session: AsyncSession, link_id: UUID, link_name: str,
                           act: BrokerCashActivity, *, seeding: bool = False) -> str:
    """One activity in the session's transaction (the caller commits): "seen" (claimed
    before), "matched", "booked", "alert" (told, not booked) or, with `seeding`,
    "unmatched" (claimed, no alert, nothing booked)."""
    if not await run_job_once(session, JOB, f"{link_id}:{act.id}"):
        return "seen"
    linked = await _linked(session, link_id)
    jtype = journal_type(act)
    matched = (await find_match(session, [p[0] for p in linked], act, jtype)
               if jtype is not None else None)
    if seeding:
        return "matched" if matched is not None else "unmatched"
    lines = [_head(act), f"Conto: «{link_name}» · {act.day:%d/%m/%Y}"]
    if matched is not None:
        lines.append("✅ Già nel registro (registrato prima): nessuna nuova scrittura.")
        await _send(session, "\n".join(lines))
        return "matched"
    targets = [p for p in linked if not p[2]]
    reason: str | None
    if jtype is None:
        reason = f"tipo {act.kind} non gestito"
    elif len(targets) != 1:
        reason = ("nessun portafoglio collegato al conto" if not targets
                  else "più portafogli collegati al conto: scegli tu dove registrarlo")
    else:
        reason = await _book(session, targets[0][0], act, jtype, link_name)
    if reason is None:
        lines.append(f"Portafoglio: «{targets[0][1]}»")
        lines.append(f"✅ Registrato da solo come {BOOKED_AS[jtype]}.")
        await _send(session, "\n".join(lines))
        return "booked"
    lines.append(f"⚠️ Non registrato: {reason}.")
    lines.append(portal_hint((targets[0][0], targets[0][1]) if len(targets) == 1 else None,
                             deposit=act.amount > 0))
    await _send(session, "\n".join(lines))
    log.warning("cash activity %s of %s not booked: %s", act.id, link_name, reason)
    return "alert"


# --- state ------------------------------------------------------------------------------


async def _watch(session: AsyncSession, link_id: UUID) -> CashMovementWatch:
    """The link's state row, locked (created when missing)."""
    await session.execute(insert(CashMovementWatch).values(link_id=link_id)
                          .on_conflict_do_nothing())
    return await session.scalar(select(CashMovementWatch)
                                .where(CashMovementWatch.link_id == link_id)
                                .with_for_update().execution_options(populate_existing=True))


async def _read_failed(sm: async_sessionmaker[AsyncSession], link_id: UUID, name: str,
                       err: Exception, now: datetime) -> None:
    log.warning("cash movements of link %s not read: %s", link_id, err)
    async with sm() as session:
        watch = await _watch(session, link_id)
        if watch.error_since is None:
            watch.error_since = now
            await _send(session, (
                f"⚠️ Movimenti di soldi: non riesco a controllare il conto «{name}». Riprovo ogni "
                f"{CASH_MOVEMENT_INTERVAL_S // 60} minuti; il resto continua. Non lo ripeto "
                "finché la lettura non torna."), category="system")
        await session.commit()


async def _read_ok(session: AsyncSession, watch: CashMovementWatch, name: str) -> None:
    if watch.error_since is not None:
        log.info("cash movements of %s readable again", name)
        watch.error_since = None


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


async def _alpaca(sm: async_sessionmaker[AsyncSession], link_id: UUID, name: str,
                  adapter: BrokerAdapter, today: date, now: datetime) -> int:
    async with sm() as session:
        seeded = (await _watch(session, link_id)).seeded_at is not None
        await session.commit()
    days = LOOKBACK_DAYS if seeded else SEED_LOOKBACK_DAYS
    acts = await adapter.cash_activities(today - timedelta(days=days))
    if acts is None:
        return 0
    if not seeded:
        return await _seed(sm, link_id, name, acts, now)
    booked = 0
    for act in acts:
        try:
            async with sm() as session:
                outcome = await process_activity(session, link_id, name, act)
                await session.commit()
            booked += outcome == "booked"
            if outcome != "seen":
                log.info("cash activity %s of %s: %s", act.id, name, outcome)
        except Exception:
            log.exception("cash activity %s of %s not processed", act.id, name)
    async with sm() as session:
        await _read_ok(session, await _watch(session, link_id), name)
        await session.commit()
    return booked


async def _seed(sm: async_sessionmaker[AsyncSession], link_id: UUID, name: str,
                acts: list[BrokerCashActivity], now: datetime) -> int:
    """First run: everything claimed without alerts, one summary (module docstring)."""
    async with sm() as session:
        watch = await _watch(session, link_id)
        if watch.seeded_at is not None:  # another pass got there first
            await session.commit()
            return 0
        missing: list[BrokerCashActivity] = []
        known = 0
        for act in acts:
            outcome = await process_activity(session, link_id, name, act, seeding=True)
            if outcome == "unmatched":
                missing.append(act)
            elif outcome == "matched":
                known += 1
        if acts:
            lines = [f"💶 Conto «{name}»: controllo dei movimenti di soldi attivo.",
                     f"Movimenti passati letti: {len(acts)}; già nel registro: {known}."]
            if missing:
                lines.append("Non trovati nel registro (non li registro da solo: "
                             "controllali tu e, se serve, registrali dal portale):")
                lines += [f"• {a.day:%d/%m/%Y} {LABELS.get(a.kind, a.kind)}"
                          f"{' ' + a.symbol if a.symbol else ''} "
                          f"{money(a.amount, a.currency)}" for a in missing]
            await _send(session, "\n".join(lines), level="info")
        watch.seeded_at = now
        await _read_ok(session, watch, name)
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


async def _etoro(sm: async_sessionmaker[AsyncSession], qs: QuoteSource, link_id: UUID,
                 name: str, adapter: BrokerAdapter) -> None:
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
        linked = [p for p in await _linked(session, link_id) if not p[2]]
        watch = await _watch(session, link_id)
        await _read_ok(session, watch, name)
        gap = credit - ours
        tol = cash_tolerance(abs(ours), eur) + FX_BAND_PCT * foreign
        if watch.baseline_gap is None:
            watch.baseline_gap, watch.pending_gap = gap, None
        elif abs(gap - watch.baseline_gap) <= tol:
            watch.baseline_gap, watch.pending_gap = gap, None
        elif busy:
            watch.pending_gap = None  # a trade being synced: wait
        elif watch.pending_gap is not None and abs(gap - watch.pending_gap) <= tol:
            delta = gap - watch.baseline_gap
            label = "entrata" if delta > 0 else "uscita"
            only = (linked[0][0], linked[0][1]) if len(linked) == 1 else None
            await _send(session, "\n".join([
                f"{MONEY_HEAD} · movimento di cassa non spiegato {money(delta, ccy)}",
                f"Conto: «{name}» (eToro): contanti in {label} che nessuna operazione o "
                "commissione registrata spiega.",
                "Importo dedotto dalla cassa: non lo registro da solo.",
                portal_hint(only, deposit=delta > 0)]))
            log.warning("eToro link %s: unexplained cash move %s %s", name, delta, ccy)
            watch.baseline_gap, watch.pending_gap = gap, None
        else:
            watch.pending_gap = gap
        await session.commit()


async def watch_cash_movements(sm: async_sessionmaker[AsyncSession], qs: QuoteSource, *,
                               now: datetime | None = None,
                               live_http_factory: Callable | None = None) -> int:
    """Every enabled real-money link of WATCHED_KINDS once (module docstring); returns
    the journals booked. `live_http_factory(link_id)`: the live client (default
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
                    await _etoro(sm, qs, link_id, name, adapter)
                else:
                    booked += await _alpaca(sm, link_id, name, adapter, today, now)
        except Exception as e:  # noqa: BLE001  (one link's failure never stops the others)
            try:
                await _read_failed(sm, link_id, name, e, now)
            except Exception:
                log.exception("cash movements of link %s: failure not recorded", link_id)
    return booked
