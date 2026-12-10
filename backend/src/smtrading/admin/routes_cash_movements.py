"""«Movimenti dei conti reali» (Matteo, 10/12): the movements of money seen on the real
accounts by brokers.cash_movements, the per-account last read, the three switches («Avvisi
Telegram», «Registrazione automatica», «Avvisa il CEO»), the CEO's Paperclip issue of each
movement, and the admin's «Registra» / «Ignora» on a movement still to register (a
registration tells the agents, `cash.movement`, unless the movement was told when seen).

Reads for every user, writes for admins only (`require_access`). «Registra» runs once:
the row is locked and must still be `da_registrare` (a second call is refused; with the
same Idempotency-Key the first answer is replayed); it books through the same paths as the
job (`book_movement`: capital and eToro with portfolios.service deposit / withdraw) and
marks the row `abbinato`. The broker cash is not checked again (the movement was read at
the broker)."""

from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select

from smtrading.admin.auth import CurrentAdmin, DbSession, RedisClient, require_access
from smtrading.admin.common import Quotes, _transaction
from smtrading.admin.idempotency import Idempotency, idempotent
from smtrading.brokers.cash_movement_agents import tell_agents
from smtrading.brokers.cash_movements import (
    WATCHED_KINDS,
    NotBooked,
    book_movement,
    linked_portfolios,
    load_settings,
    save_settings,
)
from smtrading.brokers.live.models import (
    CASH_MOVEMENT_CATEGORIES,
    CashMovement,
    CashMovementWatch,
)
from smtrading.brokers.models import BrokerLink
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.mcp.dto import parse_int, to_jsonable
from smtrading.portfolios.models import Portfolio

router = APIRouter(prefix="/api", tags=["cash-movements"],
                   dependencies=[Depends(require_access)])

DEFAULT_LIMIT = 200
MAX_LIMIT = 500
REASON_MAX = 300


class SettingsIn(BaseModel):
    alerts: bool | None = None
    auto_book: bool | None = None
    ceo: bool | None = None


class RegisterIn(BaseModel):
    portfolio_id: UUID | None = None


class IgnoreIn(BaseModel):
    reason: str


def _dto(row: CashMovement, link_name: str, portfolio_name: str | None) -> dict:
    return {
        "id": row.id, "link_id": str(row.link_id), "link_name": link_name,
        "broker_id": row.broker_id, "kind": row.kind, "category": row.category,
        "day": row.day.isoformat(), "amount": to_jsonable(row.amount),
        "currency": row.currency, "symbol": row.symbol, "status": row.status,
        "journal_id": to_jsonable(row.journal_id),
        "portfolio_id": to_jsonable(row.portfolio_id), "portfolio_name": portfolio_name,
        "note": row.note, "resolved_by": row.resolved_by,
        "resolved_at": to_jsonable(row.resolved_at), "created_at": to_jsonable(row.created_at),
        "value_before_eur": to_jsonable(row.value_before_eur),
        "value_after_eur": to_jsonable(row.value_after_eur),
        "ceo_status": row.ceo_status, "ceo_issue_identifier": row.ceo_issue_identifier,
        "ceo_error": row.ceo_error,
    }


async def _one(session, movement_id: int) -> dict:
    row = (await session.execute(
        select(CashMovement, BrokerLink.name, Portfolio.name)
        .join(BrokerLink, BrokerLink.id == CashMovement.link_id)
        .outerjoin(Portfolio, Portfolio.id == CashMovement.portfolio_id)
        .where(CashMovement.id == movement_id))).one()
    return _dto(*row)


@router.get("/cash-movements")
async def get_cash_movements(session: DbSession, link_id: UUID | None = None,
                             category: str | None = None,
                             limit: int = DEFAULT_LIMIT) -> list[dict]:
    """Newest first (date, then id)."""
    n = parse_int(limit, "limit", 1, MAX_LIMIT)
    q = (select(CashMovement, BrokerLink.name, Portfolio.name)
         .join(BrokerLink, BrokerLink.id == CashMovement.link_id)
         .outerjoin(Portfolio, Portfolio.id == CashMovement.portfolio_id)
         .order_by(CashMovement.day.desc(), CashMovement.id.desc()).limit(n))
    if link_id is not None:
        q = q.where(CashMovement.link_id == link_id)
    if category:
        if category not in CASH_MOVEMENT_CATEGORIES:
            raise SMTError(ErrorCode.INVALID_ORDER, "tipo di movimento non valido",
                           {"field": "category"})
        q = q.where(CashMovement.category == category)
    return [_dto(*r) for r in (await session.execute(q)).all()]


@router.get("/cash-movements/status")
async def get_cash_movements_status(session: DbSession) -> dict:
    """The real accounts watched, with their last read; the two switches."""
    rows = (await session.execute(
        select(BrokerLink, CashMovementWatch)
        .outerjoin(CashMovementWatch, CashMovementWatch.link_id == BrokerLink.id)
        .where(BrokerLink.kind.in_(WATCHED_KINDS), BrokerLink.live_state.is_not(None))
        .order_by(BrokerLink.name))).all()
    accounts = []
    for link, watch in rows:
        accounts.append({
            "link_id": str(link.id), "name": link.name, "kind": link.kind,
            "enabled": link.enabled,
            "portfolios": [{"id": str(pid), "name": name}
                           for pid, name, archived in await linked_portfolios(session, link.id)
                           if not archived],
            "last_read_at": to_jsonable(watch.last_read_at) if watch else None,
            "last_outcome": watch.last_outcome if watch else None,
            "last_error": watch.last_error if watch else None,
            "error_since": to_jsonable(watch.error_since) if watch else None,
        })
    return {"accounts": accounts, "settings": await load_settings(session)}


@router.put("/cash-movements/settings")
async def put_cash_movements_settings(body: SettingsIn, admin: CurrentAdmin,
                                      session: DbSession, redis: RedisClient) -> dict:
    async with _transaction(session, redis):
        settings = await save_settings(session, alerts=body.alerts, auto_book=body.auto_book,
                                       ceo=body.ceo)
    return settings


async def _locked(session, movement_id: int) -> CashMovement:
    row = await session.get(CashMovement, movement_id, with_for_update=True)
    if row is None:
        raise SMTError(ErrorCode.NOT_FOUND, "movimento non trovato", {"field": "id"})
    return row


@router.post("/cash-movements/{movement_id}/register")
async def register_cash_movement(
    movement_id: int, body: RegisterIn, admin: CurrentAdmin, session: DbSession,
    redis: RedisClient, qs: Quotes,
    idem: Annotated[Idempotency, Depends(idempotent("cash_movement_register"))],
) -> dict:
    async def run() -> dict:
        async with _transaction(session, redis):
            row = await _locked(session, movement_id)
            if row.status != "da_registrare":
                raise SMTError(ErrorCode.INVALID_ORDER,
                               "movimento già gestito: si registrano solo quelli da registrare",
                               {"field": "status"})
            portfolio_id = body.portfolio_id
            if portfolio_id is None:
                targets = [p for p in await linked_portfolios(session, row.link_id)
                           if not p[2]]
                if len(targets) != 1:
                    raise SMTError(ErrorCode.INVALID_ORDER,
                                   "scegli il portafoglio in cui registrarlo",
                                   {"field": "portfolio_id"})
                portfolio_id = targets[0][0]
            link_name = await session.scalar(
                select(BrokerLink.name).where(BrokerLink.id == row.link_id))
            try:
                await book_movement(session, row, portfolio_id, author_type="admin",
                                    author_id=admin.email, link_name=link_name)
            except NotBooked as e:
                raise SMTError(ErrorCode.INVALID_ORDER, f"non registrato: {e.reason}",
                               {"field": "portfolio_id"}) from None
            row.status, row.resolved_by = "abbinato", admin.email
            row.resolved_at = datetime.now(UTC)
            row.note = "registrato dal pannello"
            # the agents told once (a movement told when seen is not told again)
            await tell_agents(session, qs, row, booked=True, source="pannello")
        return await _one(session, movement_id)

    return await idem.run(run)


@router.post("/cash-movements/{movement_id}/ignore")
async def ignore_cash_movement(movement_id: int, body: IgnoreIn, admin: CurrentAdmin,
                               session: DbSession, redis: RedisClient) -> dict:
    reason = " ".join(body.reason.split())
    if not reason or len(reason) > REASON_MAX:
        raise SMTError(ErrorCode.INVALID_ORDER,
                       f"scrivi il motivo (al massimo {REASON_MAX} caratteri)",
                       {"field": "reason"})
    async with _transaction(session, redis):
        row = await _locked(session, movement_id)
        if row.status not in ("da_registrare", "solo_avviso"):
            raise SMTError(ErrorCode.INVALID_ORDER,
                           "si ignorano solo i movimenti da registrare o solo avviso",
                           {"field": "status"})
        row.status, row.note = "ignorato", reason
        row.resolved_by, row.resolved_at = admin.email, datetime.now(UTC)
    return await _one(session, movement_id)
