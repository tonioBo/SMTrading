"""The agents notice money moving on the real accounts by themselves (spec
2026-12-10-movimenti-soldi-conti-reali-design.md, point 5; Matteo's «Registro + sveglia al CEO»
of 10/12).

The event. Every movement of `brokers.cash_movements` (booked by the job, matched, still to
register or alert only, an eToro unexplained change, registered from the panel) and every
deposit or withdrawal registered on the portal on a portfolio of a real-money link becomes ONE
`cash.movement` activity (level `warning`; not sent by the activity planner: the money alert
already went) on the movement's portfolio, so the agents of that portfolio read it in
`get_activity_feed`. With several portfolios on the link and the movement booked on none, one
row per portfolio of the link (each agent sees its own); a link with no portfolio tells nobody.
It replaces the plain `portfolio.cash` activity of the same deposit (`activity=False`).
`data`: movement_id, link, portfolio, kind, category, amount, currency, amount_eur,
value_before_eur, value_after_eur, change_pct, booked, journal_id, source (`broker` |
`portale` | `pannello`). The account's value is the EUR equity of the link's portfolios not
archived (`value_portfolio`): with the movement in our ledger (`booked`) the value now is the
value after; otherwise the value now is the value before and the value after adds the amount.
A valuation that fails leaves the values null (the event still goes). Once per movement: the
row keeps its event (`activity_id`); a portal deposit the job matches later adopts the portal's
event (same journal); a portal entry that registers a movement already told resolves its row
(`abbinato`) and tells nothing new; on a link without a list of movements (eToro) the portal
entry gets a row of its own (`portale:<journal>`, kind PORTALE) so the CEO is told once too.

The CEO. A movement with |amount_eur| / value_before_eur >= CEO_THRESHOLD (a value before of
0 or less counts) is `ceo_status` `da_avvisare` (`spento` with the panel's «Avvisa il CEO»
off). `wake_ceo` (after every pass of the watcher, no transaction open during the calls)
opens ONE Paperclip issue per such row with `paperclip.issues.PaperclipIssues`, the only write
SMTrading makes to Paperclip (POST of the company's issues; every other write refused before
any network I/O), assigned to the CEO (`find_ceo`: by name, else the only agent with role
`ceo`), and stores its id and identifier on the row (`avvisato`). The issue only informs: it
asks to review sizes and the split among the strategies of that account within the risk profile
and to log the decision, never to open or close positions. A failure is logged, told once on
Telegram (silent, category system) and retried at the next passes (a retry first looks for
the issue by title: a timed-out POST may have created it) up to MAX_ATTEMPTS; Paperclip
switched off or incomplete gives up at once (`non_inviato`, nothing told). Nothing here ever
blocks the booking or the alerts.
"""

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.activity.mapping import ActivityDraft
from smtrading.activity.models import Activity, ActivityLevel
from smtrading.activity.service import record_activity
from smtrading.brokers.live.models import CashMovement
from smtrading.brokers.models import BrokerLink
from smtrading.engine.quotesource import QuoteSource
from smtrading.ledger.models import Journal
from smtrading.paperclip.client import PaperclipError
from smtrading.paperclip.config import PaperclipConfig, load_config
from smtrading.paperclip.issues import PaperclipIssues, find_agent_id
from smtrading.portfolios.models import Portfolio
from smtrading.risk.models import RiskProfile

log = logging.getLogger("smtrading.brokers.cash_movement_agents")

EVENT = "cash.movement"
CEO_THRESHOLD = Decimal("0.10")
CEO_NAMES = ("CEO SMTrading", "CEO")
CEO_PRIORITY = "high"
MAX_ATTEMPTS = 12  # one hour at the watcher's 5 minutes
MAX_PER_PASS = 20
ERROR_MAX = 200
PAPERCLIP_OFF = "Paperclip disattivato o incompleto"
NO_LIST_KINDS = ("etoro_live",)  # links whose movements the broker does not list
PORTAL_KIND = "PORTALE"
CATEGORY_LABEL = {"versamento": "Versamento", "prelievo": "Prelievo",
                  "interessi": "Interessi", "dividendo": "Dividendo",
                  "non_spiegato": "Movimento di cassa non spiegato"}
CENT = Decimal("0.01")

IssuesFactory = Callable[[PaperclipConfig], PaperclipIssues]


# --- numbers and text -------------------------------------------------------------------


def _plain(d: Decimal | None) -> str | None:
    """A Decimal as a short string (no trailing zeros, no exponent)."""
    if d is None:
        return None
    text = format(d.normalize(), "f")
    return "0" if text in ("-0", "") else text


def _dec(value: Any) -> Decimal | None:
    if value is None:
        return None
    try:
        d = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() else None


def _it(d: Decimal, places: str = "0.01") -> str:
    """1.234,56 (Italian separators)."""
    text = f"{d.quantize(Decimal(places)):,f}"
    return text.replace(",", "§").replace(".", ",").replace("§", ".")


def _eur(d: Decimal) -> str:
    return f"{_it(d)} €"


def _eur0(d: Decimal) -> str:
    return f"{_it(d, '1')} €"


def _pct(d: Decimal) -> str:
    text = _plain(d) or "0"
    return text.replace(".", ",")


def _amount(d: Decimal) -> str:
    """550 or 550,50 (no sign)."""
    d = abs(d)
    return _it(d, "1") if d == d.to_integral_value() else _it(d)


def _change(d: Decimal | None) -> str:
    if d is None:
        return "variazione non calcolabile"
    return f"{'+' if d > 0 else ''}{_pct(d.quantize(Decimal('0.1')))}%"


def change_pct(amount_eur: Decimal | None, before: Decimal | None) -> Decimal | None:
    if amount_eur is None or before is None or before <= 0:
        return None
    return (amount_eur / before * 100).quantize(CENT)


def ceo_due(amount_eur: Decimal | None, before: Decimal | None) -> bool:
    """The movement changes the account's value by CEO_THRESHOLD or more."""
    if amount_eur is None or before is None or amount_eur == 0:
        return False
    return before <= 0 or abs(amount_eur) / before >= CEO_THRESHOLD


# --- valuation --------------------------------------------------------------------------


async def _portfolios(session: AsyncSession, link_id: UUID) -> list[tuple[UUID, str]]:
    from smtrading.brokers.cash_movements import linked_portfolios  # (circular import)

    return [(pid, name) for pid, name, archived in await linked_portfolios(session, link_id)
            if not archived]


async def account_value_eur(session: AsyncSession, qs: QuoteSource, link_id: UUID
                            ) -> Decimal | None:
    """The EUR equity of the link's portfolios not archived; None when it cannot be valued
    (no portfolio, a rate or a quote missing)."""
    from smtrading.valuation.service import value_portfolio  # (circular import)

    pids = [pid for pid, _ in await _portfolios(session, link_id)]
    if not pids:
        return None
    try:
        async with session.begin_nested():
            total = Decimal(0)
            for pid in pids:
                total += (await value_portfolio(session, qs, pid)).equity_raw
            return total
    except Exception:  # best effort: the event goes without values
        log.warning("real account %s not valued for the money movement event", link_id,
                    exc_info=True)
        return None


async def amount_in_eur(qs: QuoteSource, amount: Decimal, ccy: str) -> Decimal | None:
    if ccy.upper() == "EUR":
        return amount
    try:
        return amount * await qs.get_fx_rate(ccy.upper(), "EUR")
    except Exception:  # best effort
        log.warning("no %s/EUR rate for the money movement event", ccy, exc_info=True)
        return None


# --- the event --------------------------------------------------------------------------


def _summary(category: str, amount: Decimal, ccy: str, link_name: str,
             before: Decimal | None, after: Decimal | None, pct: Decimal | None,
             booked: bool) -> str:
    from smtrading.brokers.cash_movements import money  # (circular import)

    head = (f"Movimento di soldi sul conto reale «{link_name}»: "
            f"{CATEGORY_LABEL.get(category, category)} {money(amount, ccy)}")
    if before is None or after is None:
        value = "valore del conto non disponibile"
    else:
        value = (f"valore del conto da {_eur(before)} a {_eur(after)} "
                 f"({_change(pct) if pct is not None else 'da zero'})")
    tail = ("Già nel registro." if booked else
            "Non ancora nel registro: lo registrano gli amministratori.")
    return f"{head}; {value}. {tail} Non è un motivo per operare (§C26)."


async def _record(session: AsyncSession, qs: QuoteSource, *, link: BrokerLink,
                  portfolios: list[tuple[UUID, str]], kind: str, category: str,
                  amount: Decimal, currency: str, booked: bool, source: str,
                  journal_id: UUID | None, movement_id: int | None
                  ) -> tuple[int | None, Decimal | None, Decimal | None, Decimal | None]:
    """Records the event on each portfolio; (first activity id, amount_eur, before, after)."""
    await session.flush()  # the valuation reads the journal just posted
    amount_eur = await amount_in_eur(qs, amount, currency)
    now = await account_value_eur(session, qs, link.id)
    before = after = None
    if now is not None and amount_eur is not None:
        before, after = (now - amount_eur, now) if booked else (now, now + amount_eur)
    pct = change_pct(amount_eur, before)
    q = (lambda d: None if d is None else d.quantize(CENT))
    first: int | None = None
    for pid, pname in portfolios:
        data = {
            "movement_id": movement_id, "link": link.name, "portfolio": pname,
            "kind": kind, "category": category, "amount": _plain(amount),
            "currency": currency, "amount_eur": _plain(q(amount_eur)),
            "value_before_eur": _plain(q(before)), "value_after_eur": _plain(q(after)),
            "change_pct": _plain(pct), "booked": booked,
            "journal_id": str(journal_id) if journal_id else None, "source": source,
        }
        row = record_activity(session, ActivityDraft(
            EVENT, ActivityLevel.warning, False,
            _summary(category, amount, currency, link.name, q(before), q(after), pct,
                     booked), data), portfolio_id=pid, agent_id=None)
        if row is not None and first is None:
            await session.flush()
            first = row.id
    return first, amount_eur, before, after


def _set_ceo(row: CashMovement, amount_eur: Decimal | None, before: Decimal | None,
             settings: dict[str, bool]) -> None:
    if ceo_due(amount_eur, before):
        row.ceo_status = "da_avvisare" if settings.get("ceo", True) else "spento"
    else:
        row.ceo_status = None


async def tell_agents(session: AsyncSession, qs: QuoteSource, row: CashMovement, *,
                      booked: bool, source: str,
                      settings: dict[str, bool] | None = None) -> bool:
    """The movement's event, once (False: told before, or nobody to tell). In the caller's
    transaction; never raises for the valuation."""
    from smtrading.brokers.cash_movements import load_settings  # (circular import)

    if row.activity_id is not None:
        return False
    link = await session.get(BrokerLink, row.link_id)
    if link is None:
        return False
    if row.portfolio_id is not None:
        name = await session.scalar(select(Portfolio.name)
                                    .where(Portfolio.id == row.portfolio_id))
        portfolios = [(row.portfolio_id, name or "")]
    else:
        portfolios = await _portfolios(session, row.link_id)
    if not portfolios:
        log.info("money movement %s: no portfolio on link %s, nobody to tell", row.id,
                 link.name)
        return False
    first, amount_eur, before, after = await _record(
        session, qs, link=link, portfolios=portfolios, kind=row.kind,
        category=row.category, amount=row.amount, currency=row.currency, booked=booked,
        source=source, journal_id=row.journal_id, movement_id=row.id)
    row.activity_id, row.value_before_eur, row.value_after_eur = first, before, after
    _set_ceo(row, amount_eur, before, settings or await load_settings(session))
    await session.flush()
    return True


async def adopt_event(session: AsyncSession, row: CashMovement,
                      settings: dict[str, bool] | None = None) -> bool:
    """A movement matched with a journal the portal already told: the row takes that
    event (and its values) instead of a second one."""
    from smtrading.brokers.cash_movements import load_settings  # (circular import)

    if row.journal_id is None or row.activity_id is not None:
        return False
    event = await session.scalar(
        select(Activity).where(Activity.type == EVENT,
                               Activity.data["journal_id"].astext == str(row.journal_id))
        .order_by(Activity.id).limit(1))
    if event is None:
        return False
    data = dict(event.data or {})
    row.activity_id = event.id
    row.value_before_eur = _dec(data.get("value_before_eur"))
    row.value_after_eur = _dec(data.get("value_after_eur"))
    _set_ceo(row, _dec(data.get("amount_eur")), row.value_before_eur,
             settings or await load_settings(session))
    event.data = {**data, "movement_id": row.id}
    await session.flush()
    return True


async def tell_portal_move(session: AsyncSession, qs: QuoteSource, portfolio: Portfolio,
                           journal: Journal, signed: Decimal, currency: str, *,
                           author: str | None) -> bool:
    """A deposit (signed > 0) or withdrawal registered on the portal (spec point 3) told to
    the agents, in the caller's transaction; False for a portfolio not on a real-money
    link."""
    from smtrading.brokers.cash_movements import (  # (circular import)
        MARKET_TZ,
        MATCH_WINDOW_DAYS,
        load_settings,
    )

    if portfolio.broker_link_id is None:
        return False
    link = await session.get(BrokerLink, portfolio.broker_link_id)
    if link is None or link.live_state is None:
        return False
    settings = await load_settings(session)
    now = datetime.now(UTC)
    today = now.astimezone(MARKET_TZ).date()
    category = "versamento" if signed > 0 else "prelievo"
    open_row = await session.scalar(
        select(CashMovement).where(
            CashMovement.link_id == link.id, CashMovement.status == "da_registrare",
            CashMovement.journal_id.is_(None), CashMovement.amount == signed,
            CashMovement.currency == currency,
            CashMovement.category.in_((category, "non_spiegato")),
            CashMovement.day >= today - timedelta(days=MATCH_WINDOW_DAYS))
        .order_by(CashMovement.id).limit(1).with_for_update())
    if open_row is not None:  # a movement already seen at the broker: now registered
        open_row.status, open_row.journal_id = "abbinato", journal.id
        open_row.portfolio_id, open_row.note = portfolio.id, "registrato dal portale"
        open_row.resolved_by, open_row.resolved_at = author, now
        await session.flush()
        await tell_agents(session, qs, open_row, booked=True, source="portale",
                          settings=settings)
        return True
    if link.kind in NO_LIST_KINDS:  # no broker list will ever match it: a row of its own
        row = CashMovement(link_id=link.id, broker_id=f"portale:{journal.id}",
                           kind=PORTAL_KIND, category=category, day=today, amount=signed,
                           currency=currency, status="abbinato", journal_id=journal.id,
                           portfolio_id=portfolio.id, note="registrato dal portale",
                           resolved_by=author, resolved_at=now)
        session.add(row)
        await session.flush()
        await tell_agents(session, qs, row, booked=True, source="portale",
                          settings=settings)
        return True
    await _record(session, qs, link=link, portfolios=[(portfolio.id, portfolio.name)],
                  kind=PORTAL_KIND, category=category, amount=signed, currency=currency,
                  booked=True, source="portale", journal_id=journal.id, movement_id=None)
    return True


# --- the CEO ----------------------------------------------------------------------------


def find_ceo(agents: list[dict]) -> str | None:
    """The CEO's Paperclip id: by name (CEO_NAMES), else the only agent with role `ceo`."""
    for name in CEO_NAMES:
        found = find_agent_id(agents, name)
        if found:
            return found
    by_role = [str(a["id"]) for a in agents
               if a.get("id") and str(a.get("role") or "").strip().casefold() == "ceo"]
    return by_role[0] if len(by_role) == 1 else None


async def _where(session: AsyncSession, row: CashMovement
                 ) -> tuple[str, Portfolio | None]:
    """(link name, the movement's portfolio or the link's only one, else None)."""
    link_name = await session.scalar(select(BrokerLink.name)
                                     .where(BrokerLink.id == row.link_id)) or "?"
    pid = row.portfolio_id
    if pid is None:
        only = await _portfolios(session, row.link_id)
        pid = only[0][0] if len(only) == 1 else None
    return link_name, (await session.get(Portfolio, pid) if pid is not None else None)


async def issue_title(session: AsyncSession, row: CashMovement) -> str:
    """«Versamento di 550 USD sul Portafoglio Reale Alpaca: capitale da 96 € a 602 €»."""
    link_name, portfolio = await _where(session, row)
    where = portfolio.name if portfolio is not None else f"conto «{link_name}»"
    before, after = row.value_before_eur or Decimal(0), row.value_after_eur or Decimal(0)
    return (f"{CATEGORY_LABEL.get(row.category, row.category)} di {_amount(row.amount)} "
            f"{row.currency} sul {where}: capitale da {_eur0(before)} a {_eur0(after)}")


def _limits(profile: RiskProfile | None, after: Decimal) -> list[str]:
    if profile is None:
        return ["- nessun profilo di rischio sul portafoglio: limiti da `get_risk_limits`."]
    out = []
    if profile.max_order_notional_eur is not None:
        out.append(f"- ordine massimo: {_eur(profile.max_order_notional_eur)} (fisso)")
    if profile.max_position_pct is not None:
        out.append(f"- posizione massima: {_pct(profile.max_position_pct)}% = "
                   f"{_eur(after * profile.max_position_pct / 100)}")
    if profile.max_daily_loss_pct is not None:
        line = (f"- perdita giornaliera: {_pct(profile.max_daily_loss_pct)}% = "
                f"{_eur(after * profile.max_daily_loss_pct / 100)} da domani (oggi resta sul "
                "valore d'apertura)")
        if profile.max_daily_loss_eur is not None:
            line += f", e comunque al massimo {_eur(profile.max_daily_loss_eur)}"
        out.append(line)
    elif profile.max_daily_loss_eur is not None:
        out.append(f"- perdita giornaliera: {_eur(profile.max_daily_loss_eur)} (fissa)")
    if profile.options_enabled:
        out.append(f"- opzioni: al massimo {_pct(profile.options_max_pct)}% = "
                   f"{_eur(after * profile.options_max_pct / 100)}")
    return out or ["- il profilo non fissa limiti in euro o in percentuale."]


async def issue_text(session: AsyncSession, row: CashMovement) -> str:
    from smtrading.brokers.cash_movements import money  # (circular import)

    link_name, portfolio = await _where(session, row)
    before, after = row.value_before_eur, row.value_after_eur or Decimal(0)
    profile = (await session.get(RiskProfile, portfolio.risk_profile_id)
               if portfolio is not None and portfolio.risk_profile_id else None)
    where = (f" (portafoglio «{portfolio.name}»)" if portfolio is not None
             else " (più portafogli collegati)")
    state = ("già nel registro di SMTrading" if row.journal_id is not None else
             "non ancora nel registro: lo registrano gli amministratori")
    pct = change_pct(after - before if before is not None else None, before)
    head = [
        f"SMTrading ha visto un movimento di soldi sul conto reale «{link_name}»{where}.",
        "",
        (f"- Movimento: {CATEGORY_LABEL.get(row.category, row.category)} "
         f"{money(row.amount, row.currency)} del {row.day:%d/%m/%Y}, {state}."),
        (f"- Valore del conto: da {_eur(before or Decimal(0))} a {_eur(after)} "
         f"({_change(pct) if pct is not None else 'da zero'})."),
        "",
        ("Limiti del profilo di rischio"
         f"{f' «{profile.name}»' if profile is not None else ''} sul nuovo valore:"),
    ]
    tail = [
        "",
        ("Cosa ti chiedo: alla prima occasione rivedi le dimensioni delle posizioni e la "
         "ripartizione tra le strategie applicate a questo conto, entro il profilo di rischio, "
         "e registra la decisione con `log_decision` (anche se non cambi nulla). Regole: §C26."),
        "",
        ("**Non è una richiesta di aprire o chiudere posizioni**: un versamento o un prelievo "
         "da solo non è mai un motivo per operare."),
    ]
    return "\n".join([*head, *_limits(profile, after), *tail])


def _usable(cfg: PaperclipConfig) -> bool:
    return cfg.enabled and cfg.complete and not cfg.unreadable


async def wake_ceo(sm: async_sessionmaker[AsyncSession], *,
                   issues_factory: IssuesFactory | None = None) -> int:
    """Opens the CEO's issue of every movement `da_avvisare` (module docstring); returns
    the issues opened or adopted."""
    from smtrading.brokers.cash_movements import CASH_MOVEMENT_INTERVAL_S, _send

    async with sm() as session:
        due = list(await session.scalars(
            select(CashMovement).where(CashMovement.ceo_status == "da_avvisare")
            .order_by(CashMovement.id).limit(MAX_PER_PASS)))
        items = [(r.id, r.ceo_attempts, await issue_title(session, r),
                  await issue_text(session, r)) for r in due]
        cfg = await load_config(session) if due else None
        await session.commit()
    if not items:
        return 0
    results: dict[int, tuple[str, str | None, str]] = {}
    if cfg is None or not _usable(cfg):
        results = {i: ("off", None, PAPERCLIP_OFF) for i, *_ in items}
    else:
        factory = issues_factory or (lambda c: PaperclipIssues(c))
        try:
            async with factory(cfg) as client:
                ceo = find_ceo(await client.agents())
                if ceo is None:
                    raise PaperclipError("agente CEO non trovato")
                for mid, attempts, title, text in items:
                    try:
                        found = (await client.open_issue_with_title(title)
                                 if attempts else None)
                        if found:
                            results[mid] = ("ok", None, found)
                        else:
                            iid, ident = await client.create_issue_record(
                                title=title, description=text, assignee_agent_id=ceo,
                                priority=CEO_PRIORITY)
                            results[mid] = ("ok", iid, ident)
                    except PaperclipError as e:
                        results[mid] = ("err", None, e.message)
        except PaperclipError as e:
            for mid, *_ in items:
                results.setdefault(mid, ("err", None, e.message))
        except Exception:  # never blocks the watcher
            log.exception("CEO issue of the money movements not opened")
            for mid, *_ in items:
                results.setdefault(mid, ("err", None, "errore inatteso"))
    opened = 0
    titles = {mid: title for mid, _, title, _ in items}
    async with sm() as session:
        for mid, (outcome, iid, value) in results.items():
            row = await session.get(CashMovement, mid, with_for_update=True)
            if row is None or row.ceo_status != "da_avvisare":
                continue
            if outcome == "ok":
                row.ceo_status, row.ceo_issue_id = "avvisato", iid
                row.ceo_issue_identifier, row.ceo_error = value, None
                opened += 1
                log.info("money movement %s: CEO issue %s", mid, value)
                continue
            row.ceo_error = value[:ERROR_MAX]
            if outcome == "off":
                row.ceo_status = "non_inviato"
                log.info("money movement %s: CEO not told (%s)", mid, value)
                continue
            row.ceo_attempts += 1
            log.warning("money movement %s: CEO issue not opened (%s), attempt %s", mid,
                        value, row.ceo_attempts)
            if not row.ceo_failure_told:
                row.ceo_failure_told = True
                await _send(session, (
                    f"⚠️ Movimenti di soldi: non riesco ad avvisare il CEO in Paperclip "
                    f"(«{titles[mid]}»): {value}. Riprovo ogni "
                    f"{CASH_MOVEMENT_INTERVAL_S // 60} minuti per un'ora; registrazione e "
                    "avvisi vanno avanti. Non lo ripeto."), category="system")
            if row.ceo_attempts >= MAX_ATTEMPTS:
                row.ceo_status = "non_inviato"
        await session.commit()
    return opened
