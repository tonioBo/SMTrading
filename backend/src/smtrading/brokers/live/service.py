"""The activation flow of a real-money link and the real portfolio's TOTP actions.

keys (`configured`) -> read-only test -> optional dry run (`dry_run`) -> «Attiva denaro
reale» (`armed`, TOTP) -> one-click disarm (back to `configured`, no TOTP).

- The keys are encrypted with `aad=b"broker_live"` and never returned: only `••••` plus
  the last 4 characters of the key ID (`key_masked`) and the masked account ID.
- Every function that decrypts or receives keys registers them with `register_secret`
  (masked in every log text of the process).
- The read-only test does only GET requests, outside any transaction (no network I/O
  under a lock); a different account behind the same credentials puts the link back in
  `configured` and every linked portfolio in reduce-only (one critical alert,
  `live.account_changed`). Keys replaced while the test ran: its result is discarded.
  An Alpaca or eToro account (CASH_ONLY_KINDS) must be a cash account (`account_type`
  "cash": Alpaca multiplier 1; eToro only unleveraged long positions, no copy trading):
  any other account fails the test and cannot be armed.
- Arming needs the admin TOTP, the three confirmations and the link name, a successful
  read-only test of an empty account from the last 15 minutes, a working Telegram (a
  test message sent in the last 24 hours) and linked portfolios that pass
  `check_live_portfolio` (a base currency may differ from the account's since plan 9).
  It never
  bypasses the kill switch or a trading halt: the live gate and the pre-trade checks
  still apply.
- Disarming rejects the never-sent orders through engine.service.reject_broker_order
  (held bracket children canceled, notified, untracked) with one `live.order.rejected`
  each; the others get a cancellation request.
- Several portfolios may share one real-money link (plan 9, Task 11), each with its cash
  quota (brokers.live.quotas): linking one needs Σ quotas (the new one included) within
  the broker's available cash. The first portfolio of a link needs an empty account; the
  next ones a fresh read-only test (not of an empty account) and an `ok` recent
  reconciliation of every portfolio already linked. Unlinking is per portfolio, refused
  with real positions open.
- Linking a portfolio (allowed in `dry_run` and `armed`), resuming it after an automatic
  reduce-only and «Chiudi tutte le posizioni reali» (`armed` only) need the TOTP too.
- Lock order (R8.9, portfolios.locks): link (FOR NO KEY UPDATE), portfolio, orders.
- Every step is recorded in the append-only `live_audit`.
"""

import asyncio
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
from redis.asyncio import Redis
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from smtrading.admin.auth import check_step_up_totp
from smtrading.admin.common import MASK, redact
from smtrading.admin.models import AdminUser
from smtrading.brokers.live import CASH_ONLY_KINDS, LIVE_KINDS
from smtrading.brokers.live.account import (
    LIVE_FIELDS,
    account_fingerprint,
    decrypt_live_config,
    encrypt_live_config,
    key_masked,
    live_secrets,
    register_config_secrets,
    snapshot_record,
)
from smtrading.brokers.live.audit import record_live_audit
from smtrading.brokers.live.gate import LiveClient, make_live_client
from smtrading.brokers.live.models import LiveAudit, LiveState
from smtrading.brokers.live.protect import (
    live_alert,
    record_live_order_activity,
    trip_reduce_only,
)
from smtrading.brokers.live.quotas import (
    link_quotas,
    linked_portfolios,
    quota_pairs,
    quotas_total,
    unassigned,
)
from smtrading.brokers.models import BrokerLink, Reconciliation
from smtrading.brokers.registry import adapter_class
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.common.money import decimal_to_str
from smtrading.engine.execution import broker_live
from smtrading.engine.models import (
    OPEN_STATUSES,
    BrokerState,
    Order,
    OrderSide,
    OrderStatus,
    OrderType,
    TimeInForce,
)
from smtrading.engine.quotesource import MemoQuoteSource, QuoteSource
from smtrading.engine.service import reject_broker_order
from smtrading.events import POST_COMMIT_KEY, dispatch_post_commit, queue_event
from smtrading.instruments.models import AssetClass, Instrument
from smtrading.instruments.service import floor_to_lot, position_lot
from smtrading.portfolios.locks import lock_broker_link, lock_live_portfolio, lock_portfolio
from smtrading.portfolios.models import Portfolio, PortfolioStatus
from smtrading.portfolios.service import (
    allow_live_resume,
    get_cash_balances,
    is_live_reason,
    set_portfolio_status,
)
from smtrading.positions.models import Position
from smtrading.risk.models import RiskProfile
from smtrading.telegram.config import is_ready, load_config
from smtrading.telegram.models import TelegramOutbox

log = logging.getLogger(__name__)

LIVE_TEST_MAX_AGE_S = 900
TELEGRAM_TEST_MAX_AGE = timedelta(hours=24)
KEYS_REPLACED_REASON = "chiavi sostituite"
ACCOUNT_CHANGED_REASON = "conto cambiato"
DISARMED_MESSAGE = "denaro reale disattivato"
DISARM_REASON_MAX = 200
TOTP_REQUIRED_MESSAGE = "Attiva prima l'autenticazione a due fattori"
NOT_DEDICATED_MESSAGE = "Il conto non è dedicato: chiudi posizioni e ordini dall'app del broker"
CASH_ACCOUNT_MESSAGE = "Il conto Alpaca deve essere un conto cash (senza margine)"
ETORO_CASH_ACCOUNT_MESSAGE = ("Il conto eToro deve avere solo posizioni senza leva, niente"
                              " posizioni short né copy trading")
_CASH_ACCOUNT_MESSAGES = {"etoro_live": ETORO_CASH_ACCOUNT_MESSAGE}
KEYS_CHANGED_MESSAGE = "chiavi sostituite durante il test: ripeti il test"
FLATTEN_NOT_ARMED_MESSAGE = ("denaro reale non attivo sul collegamento: chiudi le posizioni"
                             " dall'app del broker")
CLOSE_REAL_POSITIONS_MESSAGE = "Chiudi prima le posizioni reali"
RECONCILED_AT_KEY = "reconciled_at"  # in last_account_snapshot: the last live reconciliation



@dataclass(frozen=True)
class Actor:
    """Who did it (an admin email, `system`, `cli`), from where."""

    email: str
    ip: str | None = None
    user_agent: str | None = None


def _who(actor: Actor | str) -> dict[str, str | None]:
    if isinstance(actor, Actor):
        return {"actor": actor.email, "ip": actor.ip, "user_agent": actor.user_agent}
    return {"actor": str(actor), "ip": None, "user_agent": None}


def _invalid(message: str, field: str, **details: Any) -> SMTError:
    return SMTError(ErrorCode.INVALID_ORDER, message,
                    {"field": field, **{k: str(v) for k, v in details.items()}})


def _now() -> datetime:
    return datetime.now(UTC)


# -- keys ------------------------------------------------------------------------------

def _clean_config(kind: str, config: dict) -> dict:
    if kind not in LIVE_KINDS:
        raise _invalid(f"tipo di collegamento reale sconosciuto: {kind}", "kind")
    key_field, secret_field, extra = LIVE_FIELDS[kind]
    base = config.get("base_url")
    if base and str(base).rstrip("/") != adapter_class(kind).BASE_URL:
        raise SMTError(ErrorCode.FORBIDDEN, f"{kind}: base URL non consentito",
                       {"field": "base_url"})
    unknown = set(config) - {key_field, secret_field, "base_url"} - extra
    if unknown:
        raise _invalid(f"campi non ammessi: {', '.join(sorted(unknown))}", min(unknown))
    out: dict[str, Any] = {}
    for f in (key_field, secret_field):
        value = config.get(f)
        if not isinstance(value, str) or not value.strip():
            raise _invalid(f"{f} obbligatorio", f)
        if value.startswith(MASK):
            raise _invalid(f"inserisci la chiave completa in {f}", f)
        out[f] = value.strip()
    for f in extra:
        if f in config:
            out[f] = config[f]
    return out


async def _validate_with_adapter(kind: str, config: dict) -> None:
    """Builds the adapter on a client that can never send anything (config check only)."""
    client = offline_live_client(uuid.uuid4())
    try:
        adapter_class(kind)(dict(config), client)
    finally:
        await client.aclose()


def _refuse(request: httpx.Request) -> httpx.Response:
    raise RuntimeError("adattatore live in sola configurazione: nessuna richiesta di rete")


def offline_live_client(link_id: uuid.UUID, sessionmaker: async_sessionmaker | None = None
                    ) -> LiveClient:
    """A LiveClient whose inner transport refuses every request (config-only adapters)."""
    return make_live_client(sessionmaker, link_id, inner=httpx.MockTransport(_refuse))


# -- link lookups --------------------------------------------------------------------

async def _live_link(session: AsyncSession, link_id: uuid.UUID, *, lock: bool = True
                     ) -> BrokerLink:
    """The real-money link; with `lock` FOR NO KEY UPDATE, before any portfolio (R8.9)."""
    if lock:
        link = await lock_broker_link(session, link_id)
    else:
        link = await session.scalar(select(BrokerLink).where(BrokerLink.id == link_id))
    if link is None or link.kind not in LIVE_KINDS:
        raise SMTError(ErrorCode.NOT_FOUND, "collegamento reale non trovato",
                       {"link_id": str(link_id)})
    return link


_linked_portfolios = linked_portfolios  # in id order (R8.9)


def _require_totp_enabled(admin: AdminUser) -> None:
    if not admin.totp_enabled or admin.totp_secret_encrypted is None:
        raise SMTError(ErrorCode.FORBIDDEN, TOTP_REQUIRED_MESSAGE, {"field": "totp"})


async def _verify_totp(redis: Redis, admin: AdminUser, totp: str | None) -> None:
    try:
        await check_step_up_totp(redis, admin, totp)
    except SMTError as e:
        raise SMTError(e.code, e.message, {**(e.details or {}), "field": "totp"}) from None


# -- keys ----------------------------------------------------------------------------

async def save_live_keys(
    session: AsyncSession, *, name: str, kind: str, config: dict, actor: Actor,
    link_id: uuid.UUID | None = None,
) -> BrokerLink:
    """A new real-money link, or new keys for an existing one: always `configured` (a
    new read-only test and a new TOTP are needed to arm it again)."""
    clean = _clean_config(kind, config)
    register_config_secrets(kind, clean)
    await _validate_with_adapter(kind, clean)
    name = name.strip()
    if not name:
        raise _invalid("nome obbligatorio", "name")
    clash = select(BrokerLink.id).where(BrokerLink.name == name)
    if link_id is not None:
        clash = clash.where(BrokerLink.id != link_id)
    if await session.scalar(clash) is not None:
        raise _invalid(f"il collegamento {name} esiste già", "name")
    if link_id is None:
        link = BrokerLink(name=name, kind=kind, live_state=LiveState.configured,
                          health_failures=0)
        session.add(link)
    else:
        link = await _live_link(session, link_id)
        if link.kind != kind:
            raise _invalid("il tipo del collegamento non si può cambiare", "kind")
        if link.live_state in (LiveState.armed, LiveState.dry_run):
            await disarm_live_link(session, link.id, actor=actor, reason=KEYS_REPLACED_REASON)
        link.name = name
    link.config_encrypted = encrypt_live_config(clean)
    link.live_state = LiveState.configured
    link.armed_at = None
    link.armed_by = None
    link.last_test_at = None  # the new keys need their own read-only test
    await session.flush()
    await record_live_audit(
        session, action="keys_saved", link_id=link.id, **_who(actor),
        details={"key_masked": key_masked(kind, clean), "replaced": link_id is not None,
                 "kind": kind},
    )
    return link


# -- read-only test --------------------------------------------------------------------

def _is_empty(snapshot: dict | None) -> bool:
    return bool(snapshot) and snapshot.get("positions_count") == 0 \
        and snapshot.get("open_orders_count") == 0


def _error_text(e: Exception, secrets: list[str]) -> str:
    if isinstance(e, SMTError):
        text = e.message
    elif isinstance(e, httpx.TimeoutException | TimeoutError):
        text = "timeout"
    else:
        text = f"{type(e).__name__}: {e}"
    return redact(text, secrets)[:300]


async def test_live_link(
    sessionmaker: async_sessionmaker, link_id: uuid.UUID, *, actor: Actor,
    http: LiveClient | None = None,
) -> dict[str, Any]:
    """The read-only test (GET only, through the live gate): reads the account and stores
    its snapshot; commits on its own. A different account than the one of the previous
    test puts the link back in `configured` (orders canceled or rejected), the linked
    portfolio in reduce-only and raises a critical alert; the link then needs another test.
    Failures are recorded (`test_failed`) and raised as PROVIDER_UNAVAILABLE, keys masked."""
    async with sessionmaker() as session:
        link = await _live_link(session, link_id, lock=False)
        kind = link.kind
        keys = link.config_encrypted  # the keys this test reads with
        config = decrypt_live_config(link)
        await session.commit()
    secrets = live_secrets(kind, config)
    if http is not None and not (isinstance(http, LiveClient) and http.link_id == link_id):
        raise SMTError(ErrorCode.FORBIDDEN, "gli adattatori live richiedono il cancello")
    own = http is None
    client = http if http is not None else make_live_client(sessionmaker, link_id)
    try:  # no transaction is open during the I/O
        adapter = adapter_class(kind)(config, client)
        snap = await adapter.get_account()
    except Exception as e:  # noqa: BLE001 - every failure is recorded, then raised
        message = _error_text(e, secrets)
        async with sessionmaker() as session:
            await record_live_audit(session, action="test_failed", link_id=link_id,
                                    **_who(actor), details={"error": message})
            await session.commit()
        raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE,
                       f"test del collegamento non riuscito: {message}",
                       {"link_id": str(link_id)}) from None
    finally:
        if own:
            await client.aclose()

    now = _now()
    snapshot = snapshot_record(snap)
    empty = _is_empty(snapshot)
    fp = account_fingerprint(kind, snap.account_id)
    margin = not _cash_account(kind, snapshot)
    async with sessionmaker() as session:
        link = await _live_link(session, link_id)
        if link.config_encrypted != keys:  # replaced while the test ran: not these keys
            await record_live_audit(session, action="test_failed", link_id=link_id,
                                    **_who(actor), details={"error": KEYS_CHANGED_MESSAGE})
            await session.commit()
            raise _invalid(KEYS_CHANGED_MESSAGE, "test")
        changed = link.account_fingerprint is not None and link.account_fingerprint != fp
        link.account_fingerprint = fp
        old = link.last_account_snapshot if isinstance(link.last_account_snapshot, dict) else {}
        # the last reconciliation pass stays known (linking another portfolio needs it)
        keep = {RECONCILED_AT_KEY: old[RECONCILED_AT_KEY]} \
            if not changed and old.get(RECONCILED_AT_KEY) else {}
        link.last_account_snapshot = {**snapshot, **keep}
        link.last_snapshot_at = now
        # after a change, or on a margin account: test again
        link.last_test_at = None if changed or margin else now
        if changed:
            await account_changed(session, link, actor)
        details = {**snapshot, "empty": empty, "account_changed": changed}
        if margin:
            details["error"] = _cash_account_message(kind)
        await record_live_audit(session, action="test_failed" if margin else "test_ok",
                                link_id=link_id, **_who(actor), details=details)
        await session.commit()
    if margin:
        raise _invalid(_cash_account_message(kind), "account_type",
                       account_type=snapshot.get("account_type"))
    return {**snapshot, "empty": empty, "account_changed": changed}


test_live_link.__test__ = False  # a service function, not a pytest test


ACCOUNT_CHANGED_SUMMARY = ("Conto diverso dietro le stesse credenziali: denaro reale"
                           " disattivato, portafoglio in reduce-only")


async def account_changed(session: AsyncSession, link: BrokerLink, actor: Actor | str, *,
                          data: dict | None = None) -> list[uuid.UUID]:
    """Another account behind the keys (read-only test or reconciliation): disarmed
    (`conto cambiato`) when it was not `configured`, every linked portfolio in reduce-only
    and ONE critical alert, `live.account_changed` (the disarm and the reduce-only are
    recorded in the audit without their own alerts). The link row is locked by the
    caller. Returns the linked portfolios."""
    was = link.live_state
    if was != LiveState.configured:
        await disarm_live_link(session, link.id, actor=actor, reason=ACCOUNT_CHANGED_REASON,
                               alert=False)
    portfolios = await _linked_portfolios(session, link.id)
    for p in portfolios:
        await trip_reduce_only(session, p.id, cause="fingerprint_changed",
                               details={"link_id": link.id}, alert=False,
                               actor=_who(actor)["actor"] or "system")
    await live_alert(
        session, kind="account_changed", summary=ACCOUNT_CHANGED_SUMMARY,
        portfolio_id=portfolios[0].id if portfolios else None, link_id=link.id,
        data={"link_name": link.name, "from": was, **(data or {})},
    )
    return [p.id for p in portfolios]


# -- dry run, arm, disarm ------------------------------------------------------------------

def _test_age_ok(link: BrokerLink, now: datetime) -> bool:
    return (link.last_test_at is not None
            and now - link.last_test_at <= timedelta(seconds=LIVE_TEST_MAX_AGE_S))


def _cash_account(kind: str, snapshot: dict | None) -> bool:
    """R8.10: the account of a CASH_ONLY_KINDS link must be a cash account (Alpaca:
    multiplier 1; eToro: every position unleveraged, long, not copied)."""
    return kind not in CASH_ONLY_KINDS or (snapshot or {}).get("account_type") == "cash"


def _cash_account_message(kind: str) -> str:
    return _CASH_ACCOUNT_MESSAGES.get(kind, CASH_ACCOUNT_MESSAGE)


def _require_fresh_test(link: BrokerLink, now: datetime, *, empty: bool) -> None:
    """A read-only test of the last LIVE_TEST_MAX_AGE_S on a cash account; with `empty`
    the account holds no position and no open order too."""
    if not _test_age_ok(link, now) or link.account_fingerprint is None:
        raise _invalid("esegui il test in sola lettura (valido 15 minuti)", "test")
    if empty and not _is_empty(link.last_account_snapshot):
        raise _invalid(NOT_DEDICATED_MESSAGE, "test")
    if not _cash_account(link.kind, link.last_account_snapshot):
        raise _invalid(_cash_account_message(link.kind), "account_type")


async def set_dry_run(session: AsyncSession, link_id: uuid.UUID, on: bool, *,
                      actor: Actor) -> BrokerLink:
    link = await _live_link(session, link_id)
    if link.live_state == LiveState.armed:
        raise _invalid("disattiva prima il denaro reale", "live_state")
    if on and link.live_state != LiveState.dry_run:
        if link.last_test_at is None or link.account_fingerprint is None:
            raise _invalid("esegui prima il test in sola lettura", "test")
        if not _is_empty(link.last_account_snapshot):
            raise _invalid(NOT_DEDICATED_MESSAGE, "test")
        if not _cash_account(link.kind, link.last_account_snapshot):
            raise _invalid(_cash_account_message(link.kind), "account_type")
        link.live_state = LiveState.dry_run
        action = "dry_run_on"
    elif not on and link.live_state == LiveState.dry_run:
        link.live_state = LiveState.configured
        action = "dry_run_off"
    else:
        return link
    await session.flush()
    await record_live_audit(session, action=action, link_id=link.id, **_who(actor))
    return link


async def _telegram_ok(session: AsyncSession, now: datetime) -> bool:
    cfg = await load_config(session)
    if not is_ready(cfg) or cfg.paused:
        return False
    sent = await session.scalar(
        select(TelegramOutbox.id).where(
            TelegramOutbox.category == "test", TelegramOutbox.status == "sent",
            TelegramOutbox.sent_at >= now - TELEGRAM_TEST_MAX_AGE,
        ).limit(1))
    return sent is not None


async def arm_live_link(
    session: AsyncSession, redis: Redis, link_id: uuid.UUID, *, admin: AdminUser,
    totp: str | None, confirm_name: str, accept_risks: bool, dedicated_account: bool,
    limits_set: bool, actor: Actor, qs: QuoteSource | None = None,
) -> BrokerLink:
    """«Attiva denaro reale»: every check in order (each error names its `field`), the
    TOTP last; then `armed` with a critical alert."""
    _require_totp_enabled(admin)
    if qs is not None:  # no network under the locks: every linked portfolio's quota rates
        qs = await _prefetched_fx(session, None, link_id, qs)
    if not (accept_risks and dedicated_account and limits_set):
        raise _invalid("conferma i rischi, il conto dedicato e i limiti", "confirm")
    link = await _live_link(session, link_id)
    if (confirm_name or "").strip() != link.name:
        raise _invalid("scrivi il nome esatto del collegamento", "confirm_name")
    if link.live_state not in (LiveState.configured, LiveState.dry_run):
        raise _invalid("denaro reale già attivo", "live_state")
    now = _now()
    _require_fresh_test(link, now, empty=True)
    config = decrypt_live_config(link)
    snapshot = link.last_account_snapshot or {}
    if link.kind == "alpaca_live" and config.get("crypto_enabled") in (True, "true") \
            and snapshot.get("crypto_enabled") is not True:
        raise _invalid("la cripto non è attiva sul conto: disattivala nel collegamento",
                       "crypto_enabled")
    if not await _telegram_ok(session, now):
        raise _invalid("Telegram deve funzionare: configura il bot e invia un messaggio di"
                       " prova (ultime 24 ore)", "telegram")
    portfolios = await _linked_portfolios(session, link.id)
    for p in portfolios:
        await check_live_portfolio(session, p, link, qs=qs)
    await _verify_totp(redis, admin, totp)
    previous = link.live_state
    link.live_state = LiveState.armed
    link.armed_at = now
    link.armed_by = admin.email[:128]
    link.disarmed_reason = None
    await session.flush()
    portfolio_id = portfolios[0].id if portfolios else None
    await record_live_audit(session, action="armed", link_id=link.id,
                            portfolio_id=portfolio_id, **_who(actor),
                            details={"from": previous,
                                     "portfolios": [str(p.id) for p in portfolios]})
    await live_alert(session, kind="armed", summary=f"Denaro reale attivato su {link.name}",
                     portfolio_id=portfolio_id, link_id=link.id,
                     data={"link_name": link.name, "by": "admin"})
    return link


def _disarm_reason(reason: object) -> str:
    """The disarm reason as stored, audited and alerted: text, at most 200 characters."""
    text = reason.strip() if isinstance(reason, str) else ""
    return (text or DISARMED_MESSAGE)[:DISARM_REASON_MAX]


def _mark_disarmed(link: BrokerLink, reason: str, now: datetime) -> None:
    link.live_state = LiveState.configured
    link.armed_at = None
    link.disarmed_at = now
    link.disarmed_reason = reason


async def _settle_disarm(session: AsyncSession, link: BrokerLink, *, actor: Actor | str,
                         reason: str, previous: str | None, alert: bool) -> int:
    """The orders of a disarmed link (locked by the caller): the ones at (or maybe at)
    the broker get a cancellation request, the ones never sent are rejected; then the
    `disarmed` audit row and (with `alert`, from armed/dry_run) the alert."""
    portfolios = await _linked_portfolios(session, link.id)
    for p in portfolios:
        await lock_portfolio(session, p.id)  # lock order: link, portfolio, its orders
    orders = list(await session.scalars(
        select(Order).where(Order.broker_link_id == link.id,
                            Order.portfolio_id.in_([p.id for p in portfolios]),
                            Order.status.in_(OPEN_STATUSES))
        .order_by(Order.created_at, Order.id).with_for_update()
        .execution_options(populate_existing=True)))
    touched = 0
    now = _now()
    for o in orders:
        if o.status not in OPEN_STATUSES or o.status == OrderStatus.held:
            continue  # canceled with its entry, or waiting for an entry at the broker
        if broker_live(o):
            if o.broker_status != BrokerState.CANCEL_REQUESTED:
                o.broker_status = BrokerState.CANCEL_REQUESTED
                o.updated_at = now
                queue_event(session, "order.cancel_requested", {
                    "order_id": o.id, "portfolio_id": o.portfolio_id,
                    "agent_id": o.agent_id, "symbol": o.symbol, "by": "system",
                })
                touched += 1
        else:
            o.broker_status = None
            await reject_broker_order(session, o, ErrorCode.LIVE_NOT_ARMED, DISARMED_MESSAGE)
            await record_live_order_activity(session, o, "rejected", message=DISARMED_MESSAGE)
            touched += 1
    await session.flush()
    portfolio_id = portfolios[0].id if portfolios else None
    await record_live_audit(session, action="disarmed", link_id=link.id,
                            portfolio_id=portfolio_id, **_who(actor),
                            details={"reason": reason, "from": previous, "orders": touched})
    if alert and previous in (LiveState.armed, LiveState.dry_run):
        await live_alert(session, kind="disarmed",
                         summary=f"Denaro reale disattivato su {link.name}: {reason}",
                         portfolio_id=portfolio_id, link_id=link.id,
                         data={"link_name": link.name, "reason": reason, "orders": touched})
    return touched


async def disarm_live_link(session: AsyncSession, link_id: uuid.UUID, *,
                           actor: Actor | str, reason: str, alert: bool = True) -> int:
    """«Disattiva denaro reale» inside the caller's transaction (key replacement, account
    change): one click, no TOTP. Back to `configured`; the open orders already at (or
    maybe at) the broker get a cancellation request (BrokerSync sends the DELETE, which
    the gate always lets through), the ones never sent are rejected with LIVE_NOT_ARMED
    through engine.service.reject_broker_order (their held bracket children canceled,
    notified, untracked) with a `live.order.rejected` each. Held children of an entry at
    the broker stay with it (BrokerSync settles them). Lock order (R8.9): link,
    portfolios, orders. `alert=False`: the caller sends its own alert (an account
    change). Returns how many orders it touched. The admin and the CLI use the two-phase
    `disarm_live_link_now`."""
    reason = _disarm_reason(reason)
    link = await _live_link(session, link_id)
    previous = link.live_state
    _mark_disarmed(link, reason, _now())
    await session.flush()
    return await _settle_disarm(session, link, actor=actor, reason=reason,
                                previous=previous, alert=alert)


async def disarm_live_link_now(sessionmaker: async_sessionmaker, link_id: uuid.UUID, *,
                               actor: Actor | str, reason: object, redis=None) -> int | None:
    """The admin's and the CLI's disarm, in two phases (R8.12):

    1. its own short transaction puts the link in `configured` and commits first: from
       then on the live gate refuses every order POST and BrokerSync claims nothing;
    2. another transaction settles the orders, the audit row and the alert. If it fails
       the link stays disarmed: the failure is logged, audited (`settle_failed`) and
       alerted, and None is returned. The never-sent orders are rejected by BrokerSync
       anyway (LIVE_NOT_ARMED when it would claim them); disarming again (idempotent)
       retries the settlement and the cancellation requests.

    Returns how many orders phase 2 touched. Effects are dispatched with `redis`."""
    reason = _disarm_reason(reason)
    async with sessionmaker() as session:
        link = await _live_link(session, link_id)
        previous = link.live_state
        name = link.name
        _mark_disarmed(link, reason, _now())
        await session.commit()
    try:
        async with sessionmaker() as session:
            link = await _live_link(session, link_id)
            touched = await _settle_disarm(session, link, actor=actor, reason=reason,
                                           previous=previous, alert=True)
            await session.commit()
            await _dispatch(session, redis)
        return touched
    except asyncio.CancelledError:  # the link is disarmed: record it, then stop
        log.warning("live link %s disarmed, settling its orders was cancelled", link_id)
        await _settle_failed(sessionmaker, link_id, actor=actor, reason=reason,
                             previous=previous, name=name, redis=redis)
        raise
    except Exception:
        log.exception("live link %s disarmed, but settling its orders failed", link_id)
    await _settle_failed(sessionmaker, link_id, actor=actor, reason=reason,
                         previous=previous, name=name, redis=redis)
    return None


async def _settle_failed(sessionmaker: async_sessionmaker, link_id: uuid.UUID, *,
                         actor: Actor | str, reason: str, previous: str | None, name: str,
                         redis) -> None:
    """Phase 2 of a disarm failed: the `settle_failed` audit row and alert. A failure here
    is only logged (the link is disarmed anyway; the live monitor retries the settlement,
    `settle_disarm_leftovers`)."""
    try:
        async with sessionmaker() as session:
            await record_live_audit(session, action="disarmed", link_id=link_id,
                                    **_who(actor),
                                    details={"reason": reason, "from": previous,
                                             "settle_failed": True})
            await live_alert(
                session, kind="disarmed",
                summary=(f"Denaro reale disattivato su {name}: {reason}. Sistemazione"
                         " degli ordini non riuscita: ripeti «Disattiva denaro reale»"),
                portfolio_id=None, link_id=link_id,
                data={"link_name": name, "reason": reason, "settle_failed": True})
            await session.commit()
            await _dispatch(session, redis)
    except Exception:
        log.exception("live link %s: recording the failed settlement failed", link_id)


def _leftover_filter(link_id: uuid.UUID):
    """Open orders of a disarmed link's portfolios that a settled disarm would not leave
    as they are: never sent (rejected by the settlement) or at the broker without a
    cancellation request."""
    return (
        Order.broker_link_id == link_id,
        Order.status.in_(OPEN_STATUSES - {OrderStatus.held}),
        Order.broker_status.is_distinct_from(BrokerState.CANCEL_REQUESTED),
        Order.portfolio_id.in_(
            select(Portfolio.id).where(Portfolio.broker_link_id == link_id)),
    )


AUTO_SETTLE_REASON = "sistemazione automatica dopo la disattivazione"
# a disarm settles its own orders (phase 2) right after phase 1: the automatic retry
# waits this long, unless the last `disarmed` audit says the settlement failed
AUTO_SETTLE_GRACE = timedelta(seconds=60)


def _settle_due(link_id):
    """SQL: the link's disarm is old enough for the automatic retry, or its last
    `disarmed` audit row records a failed settlement (`settle_failed`)."""
    last_failed = (
        select(LiveAudit.details["settle_failed"].as_boolean())
        .where(LiveAudit.link_id == link_id, LiveAudit.action == "disarmed")
        .order_by(LiveAudit.id.desc()).limit(1).scalar_subquery())
    return or_(BrokerLink.disarmed_at.is_(None),
               BrokerLink.disarmed_at < func.now() - AUTO_SETTLE_GRACE,
               last_failed.is_(True))


async def settle_disarm_leftovers(sessionmaker: async_sessionmaker, *, redis=None,
                                  alert: Callable[[uuid.UUID], bool] | None = None,
                                  ) -> list[uuid.UUID]:
    """Automatic retry of a failed disarm settlement (R8.12): every `configured` link
    whose portfolios still have orders from the armed period (claimed, sent or never
    sent, `_leftover_filter`) is settled through `_settle_disarm`, as a second «Disattiva
    denaro reale» would (idempotent: checked again under the link lock). Only a disarm
    older than AUTO_SETTLE_GRACE or whose settlement failed (`_settle_due`): a disarm
    still settling its own orders (phase 2) is never raced nor alerted twice. One alert per
    settlement when `alert(link_id)` is true (the caller keeps it to one per episode).
    A failure is logged and left for the next pass. Returns the links settled."""
    async with sessionmaker() as session:
        candidates = list(await session.scalars(
            select(BrokerLink.id).where(
                BrokerLink.live_state == LiveState.configured,
                select(Order.id).where(*_leftover_filter(BrokerLink.id)).exists(),
                _settle_due(BrokerLink.id),
            ).order_by(BrokerLink.name)))
        await session.commit()
    settled: list[uuid.UUID] = []
    for link_id in candidates:
        try:
            async with sessionmaker() as session:
                link = await _live_link(session, link_id)
                if link.live_state != LiveState.configured or await session.scalar(
                        select(Order.id).where(*_leftover_filter(link_id)).limit(1)) is None \
                        or await session.scalar(select(BrokerLink.id).where(
                            BrokerLink.id == link_id, _settle_due(link_id))) is None:
                    await session.commit()
                    continue
                touched = await _settle_disarm(session, link, actor="system",
                                               reason=AUTO_SETTLE_REASON,
                                               previous=link.live_state, alert=False)
                if alert is None or alert(link_id):
                    await live_alert(
                        session, kind="disarmed",
                        summary=(f"Denaro reale disattivato su {link.name}: ordini"
                                 f" sistemati automaticamente ({touched})"),
                        portfolio_id=None, link_id=link_id,
                        data={"link_name": link.name, "orders": touched, "auto": True})
                await session.commit()
                await _dispatch(session, redis)
            settled.append(link_id)
        except Exception:
            log.exception("live link %s: automatic disarm settlement failed", link_id)
    return settled


async def _dispatch(session: AsyncSession, redis) -> None:
    try:
        await dispatch_post_commit(session, redis)
    except Exception:
        log.exception("live disarm: post-commit effects failed")


# -- the real portfolio ----------------------------------------------------------------

async def _prefetched_fx(session: AsyncSession, portfolio_id: uuid.UUID | None,
                         link_id: uuid.UUID, qs: QuoteSource) -> QuoteSource:
    """A frozen memo with the rates linking (or arming) needs: the cash currencies of the
    portfolio and of every portfolio already on the link to the account currency (their
    quotas, `quota_pairs`), read before any row lock; a rate missing then is missing
    later too (PROVIDER_UNAVAILABLE, or left out of the reference rates)."""
    own = set(await get_cash_balances(session, portfolio_id)) if portfolio_id else set()
    memo = MemoQuoteSource(qs)
    await memo.prefetch([], await quota_pairs(session, link_id, extra=own))
    memo.freeze()
    return memo


async def _current_fx_rates(session: AsyncSession, portfolio: Portfolio, link: BrokerLink,
                            qs: QuoteSource) -> dict[str, str]:
    """{currency: units of the account currency per unit} of the portfolio's cash
    currencies other than the account's, at the current rates (a missing rate is left
    out: the current rate then counts alone)."""
    ccy = str((link.last_account_snapshot or {}).get("currency") or "").upper()
    rates: dict[str, str] = {}
    for asset in sorted(await get_cash_balances(session, portfolio.id)):
        if asset.upper() == ccy:
            continue
        try:
            rates[asset.upper()] = str(await qs.get_fx_rate(asset, ccy))
        except SMTError as e:
            log.warning("live link %s: no %s/%s reference rate: %s", link.id, asset, ccy,
                        e.message)
    return rates


async def check_live_portfolio(session: AsyncSession, portfolio: Portfolio, link: BrokerLink,
                               *, qs: QuoteSource | None = None) -> None:
    """The conditions a portfolio needs to trade real money on `link` (INVALID_ORDER with
    the `field` otherwise)."""
    profile = (await session.get(RiskProfile, portfolio.risk_profile_id)
               if portfolio.risk_profile_id is not None else None)
    if profile is None or profile.max_order_notional_eur is None or (
            profile.max_daily_loss_pct is None and profile.max_daily_loss_eur is None):
        raise _invalid("il profilo di rischio deve avere un limite per ordine e un limite di"
                       " perdita giornaliera", "risk_profile")
    if profile.short_allowed:
        raise _invalid("il profilo di rischio non deve consentire lo short", "short_allowed")
    if portfolio.leverage != 1:
        raise _invalid("la leva del portafoglio deve essere 1", "leverage")
    snapshot = link.last_account_snapshot or {}
    if not snapshot:
        raise _invalid("esegui prima il test in sola lettura", "test")
    others = [p for p in await _linked_portfolios(session, link.id) if p.id != portfolio.id]
    if not _is_empty(snapshot):
        if not others:  # the first portfolio of a link needs an empty account
            raise _invalid(NOT_DEDICATED_MESSAGE, "account")
        # the account holds only what SMTrading knows: every linked portfolio reconciled
        for p in others:
            if not await _reconciled(session, link, p.id, _now()):
                raise _invalid("riconciliazione non in regola: verifica il conto prima di"
                               " collegare un altro portafoglio", "reconcile")
    broker_ccy = str(snapshot.get("currency") or "").upper()
    broker_cash = Decimal(str(snapshot.get("cash_available") or 0))
    try:
        quotas = await link_quotas(session, qs, link, include=portfolio, currency=broker_ccy)
    except SMTError as e:
        if e.code != ErrorCode.PROVIDER_UNAVAILABLE:
            raise
        raise _invalid("cambio non disponibile per confrontare la liquidità", "cash") from None
    total = quotas_total(quotas)
    if total > broker_cash:
        raise _invalid("la somma delle quote dei portafogli supera la liquidità disponibile al"
                       " broker", "cash", quotas_total=total, broker_cash=broker_cash,
                       unassigned=unassigned(broker_cash, quotas))


async def _reconciled(session: AsyncSession, link: BrokerLink, portfolio_id: uuid.UUID,
                      now: datetime) -> bool:
    """The portfolio's last reconciliation on the link is `ok` and recent: written in the
    last LIVE_TEST_MAX_AGE_S, or confirmed by a reconciliation pass in that window (rows
    are stored only when the outcome changes; every pass stamps the link snapshot with
    RECONCILED_AT_KEY)."""
    row = await session.scalar(
        select(Reconciliation)
        .where(Reconciliation.broker_link_id == link.id,
               Reconciliation.portfolio_id == portfolio_id)
        .order_by(Reconciliation.ts.desc(), Reconciliation.id.desc()).limit(1))
    if row is None or not row.ok:
        return False
    window = timedelta(seconds=LIVE_TEST_MAX_AGE_S)
    if now - row.ts <= window:
        return True
    snap = link.last_account_snapshot if isinstance(link.last_account_snapshot, dict) else {}
    try:
        at = datetime.fromisoformat(str(snap.get(RECONCILED_AT_KEY)))
    except ValueError:
        return False
    return at.tzinfo is not None and at >= row.ts and now - at <= window


async def link_live_portfolio(
    session: AsyncSession, redis: Redis, portfolio_id: uuid.UUID, link_id: uuid.UUID, *,
    admin: AdminUser, totp: str | None, actor: Actor, qs: QuoteSource | None = None,
) -> Portfolio:
    """Links a portfolio to a real-money link in `dry_run` or `armed` (TOTP)."""
    from smtrading.brokers.service import check_relink, link_portfolio

    _require_totp_enabled(admin)
    if qs is not None:  # no network under the locks: the rates first, then a frozen memo
        qs = await _prefetched_fx(session, portfolio_id, link_id, qs)
    link = await _live_link(session, link_id)  # lock order: link, then portfolio (R8.9)
    pf = await lock_live_portfolio(session, portfolio_id)
    if link.live_state not in (LiveState.dry_run, LiveState.armed):
        raise _invalid("avvia la prova a secco o attiva il denaro reale prima di collegare",
                       "live_state")
    first = not any(p.id != pf.id for p in await _linked_portfolios(session, link.id))
    _require_fresh_test(link, _now(), empty=first)
    await check_live_portfolio(session, pf, link, qs=qs)
    await check_relink(session, pf, link.id)
    await _verify_totp(redis, admin, totp)
    pf = await link_portfolio(session, pf.id, link.id, actor=actor, _allow_live=True)
    if qs is not None:
        current = await _current_fx_rates(session, pf, link, qs)
        refs = link.fx_ref_rates if isinstance(link.fx_ref_rates, dict) and not first else {}
        # the other portfolios' reference rates are kept (their drift is still measured)
        link.fx_ref_rates = {**current, **refs}
    await record_live_audit(session, action="portfolio_linked", link_id=link.id,
                            portfolio_id=pf.id, **_who(actor),
                            details={"portfolio_name": pf.name, "live_state": link.live_state})
    return pf


async def resume_live_portfolio(
    session: AsyncSession, redis: Redis, portfolio_id: uuid.UUID, *, admin: AdminUser,
    totp: str | None, actor: Actor,
) -> Portfolio:
    """«Ho verificato, riprendi»: a portfolio put in reduce-only by a live anomaly goes
    back to `active` (TOTP); a locked one a live anomaly was recorded on
    (trip_reduce_only, R8.13) goes back to the lock it had before (`locked` with the
    admin's or the risk engine's reason, live_prior_*), or to `active` when none was
    recorded. The only path that may (set_portfolio_status allow_live)."""
    _require_totp_enabled(admin)
    pf = await lock_live_portfolio(session, portfolio_id)
    if (pf.status not in (PortfolioStatus.reduce_only, PortfolioStatus.locked)
            or not is_live_reason(pf.reduce_only_reason)):
        raise _invalid("il portafoglio non è sospeso per un'anomalia del denaro reale",
                       "status")
    await _verify_totp(redis, admin, totp)
    reason = pf.reduce_only_reason
    details: dict[str, Any] = {"reason": reason}
    if (pf.status == PortfolioStatus.locked
            and pf.live_prior_status == PortfolioStatus.locked.value):
        allow_live_resume(session, pf)  # back to the lock found by the live anomaly
        pf.reduce_only_reason, pf.reduce_only_until = pf.live_prior_reason, None
        details["restored"] = {"status": pf.status, "reason": pf.reduce_only_reason}
    else:
        set_portfolio_status(session, pf, PortfolioStatus.active, allow_live=True)
    pf.live_prior_status = pf.live_prior_reason = None
    await session.flush()
    queue_event(session, "portfolio.status", {"portfolio_id": pf.id, "status": pf.status})
    if pf.broker_link_id is not None:
        await record_live_audit(session, action="resumed", link_id=pf.broker_link_id,
                                portfolio_id=pf.id, **_who(actor), details=details)
    else:
        log.warning("live portfolio %s resumed without a link: no live audit", pf.id)
    return pf


async def flatten_live_portfolio(
    session: AsyncSession, redis: Redis, qs: QuoteSource, portfolio_id: uuid.UUID, *,
    admin: AdminUser, totp: str | None, actor: Actor, now: datetime | None = None,
) -> list[uuid.UUID]:
    """«Chiudi tutte le posizioni reali» (TOTP, link `armed` only: otherwise nothing could
    be sent and the admin closes from the broker's app): one reduce-only market order per
    open position, flagged `live_flatten` (they pass the kill switch, Ruling R8.2).
    Returns the ids of the orders placed; a position whose order is refused is recorded
    in the audit details (`failed`). Each order sells the position floored to the lot; a
    position below one lot (the coin fee's remainder) is listed as `dust`, not sent. The agents' resting orders (openings included) are
    NOT canceled: the kill switch, a halt or «Disattiva denaro reale» does that."""
    from smtrading.engine.service import PlaceOrderRequest, place_order

    _require_totp_enabled(admin)
    link_id = await session.scalar(select(Portfolio.broker_link_id)
                                   .where(Portfolio.id == portfolio_id))
    link = await lock_broker_link(session, link_id) if link_id is not None else None
    pf = await lock_live_portfolio(session, portfolio_id)  # lock order: link, portfolio
    if link is None or link.kind not in LIVE_KINDS or pf.broker_link_id != link.id:
        raise _invalid("il portafoglio non è collegato a un conto reale", "portfolio_id")
    if link.live_state != LiveState.armed:
        raise _invalid(FLATTEN_NOT_ARMED_MESSAGE, "live_state")
    await _verify_totp(redis, admin, totp)
    positions = list(await session.scalars(
        select(Position).where(Position.portfolio_id == pf.id, Position.qty != 0)
        .order_by(Position.symbol)))
    placed: list[uuid.UUID] = []
    failed: list[dict[str, str]] = []
    dust: list[dict[str, str]] = []
    for pos in positions:
        asset_class, lot = (await session.execute(
            select(Instrument.asset_class, Instrument.lot_size)
            .where(Instrument.symbol == pos.symbol))).one_or_none() or (None, None)
        # in lots (Alpaca crypto: the coin fee); an EU position bought in hundredths on
        # eToro is sold whole (`position_lot`)
        qty = floor_to_lot(abs(pos.qty), position_lot(lot, asset_class))
        if qty <= 0:  # below one lot: no order can carry it, nothing to close
            dust.append({"symbol": pos.symbol, "qty": decimal_to_str(abs(pos.qty))})
            continue
        req = PlaceOrderRequest(
            portfolio_id=pf.id, symbol=pos.symbol,
            side=OrderSide.sell if pos.qty > 0 else OrderSide.buy, type=OrderType.market,
            tif=TimeInForce.gtc if asset_class == AssetClass.crypto else TimeInForce.day,
            qty=qty,
            source="admin", reduce_only=True, live_flatten=True,
        )
        mark = len(session.info.setdefault(POST_COMMIT_KEY, []))
        try:
            async with session.begin_nested():
                order = await place_order(session, qs, req, now=now, redis=redis)
            placed.append(order.id)
        except SMTError as e:
            del session.info.setdefault(POST_COMMIT_KEY, [])[mark:]  # rolled back with it
            failed.append({"symbol": pos.symbol, "code": str(e.code), "message": e.message})
    await record_live_audit(session, action="flatten", link_id=link.id, portfolio_id=pf.id,
                            **_who(actor),
                            details={"orders": placed, "failed": failed, "dust": dust})
    await live_alert(session, kind="flatten",
                     summary=f"Chiusura di tutte le posizioni reali: {len(placed)} ordini",
                     portfolio_id=pf.id, link_id=link.id,
                     data={"orders": placed, "failed": failed, "dust": dust})
    return placed
