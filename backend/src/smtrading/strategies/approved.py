"""The approved strategies of every portfolio (the «Strategie» page, «Approvate»): also the
ones that never traded yet, waiting for their first signal. Read-only.

Strategies: `signals.service.approved_strategies` (the CEO's `strategy` decisions by ref, a
modificata merged over its approval, a later respinta / sospesa / revocata removes it;
archived portfolios left out), so this list and «Segnali» always agree. Per strategy:
type, params (without the execution keys), timeframe, symbols, the `limits` the CEO wrote
(as written), the latest approving decision's summary and reason, `approved_at` (when the
approval started), `updated_at` and `approver` (the latest approving decision's time and
agent) and `status` (approvata | modificata, `strategy_states`).

Allocation: per portfolio, the latest `allocation` decision whose status
(`details.status`, else `outcome`) is approvata or modificata (proposals and informativa
ones are not allocations). A strategy's `allocation` is its entry in
`details.weights` (else `details.weights_pct`) as text: a number is a percentage, a text
as written, an object its weight / positions / note; None when the allocation does not
name it.

Portfolios by name (a strategy without a portfolio under portfolio None, last);
strategies by ref.
"""

import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.activity.models import Decision, DecisionKind
from smtrading.agents.models import Agent
from smtrading.portfolios.models import Portfolio
from smtrading.signals.service import (
    APPROVALS,
    EXECUTION_KEYS,
    _status,  # the strategy decisions' status rule (details.status, else outcome)
    approved_strategies,
    strategy_states,
)


@dataclass
class Allocation:
    ref: str | None
    decision_id: int
    at: datetime
    approver: str | None
    subject: str | None
    summary: str


@dataclass
class ApprovedStrategy:
    ref: str
    name: str
    status: str  # approvata | modificata
    type: str | None
    params: dict | None
    timeframe: str | None
    symbols: list[str]
    limits: Any  # as the CEO wrote it (usually an object), None without limits
    summary: str | None
    reason: str | None
    approved_at: datetime | None
    updated_at: datetime | None
    approver: str | None
    decision_id: int | None
    allocation: str | None  # the share in the portfolio's latest allocation


@dataclass
class PortfolioApproved:
    portfolio_id: uuid.UUID | None
    portfolio_name: str | None
    portfolio_code: str | None
    allocation: Allocation | None
    strategies: list[ApprovedStrategy] = field(default_factory=list)


def _num(v: Any) -> str | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, int | float | Decimal):
        return f"{v:g}" if isinstance(v, float) else str(v)
    if isinstance(v, str):
        try:
            return str(Decimal(v.strip().rstrip("%")))
        except InvalidOperation:
            return None
    return None


def share_text(v: Any) -> str | None:
    """A strategy's entry in an allocation's weights, as text (None when empty)."""
    if v is None or v == "" or v == {}:
        return None
    n = _num(v)
    if n is not None:
        return f"{n}%"
    if isinstance(v, str):
        return v.strip()
    if isinstance(v, dict):
        parts = []
        each = _num(v.get("weight_pct_each"))
        weight = _num(v.get("weight_pct") or v.get("weight"))
        positions = v.get("max_positions")
        if each is not None:
            parts.append(f"{each}% a posizione")
        elif weight is not None:
            parts.append(f"{weight}%")
        if isinstance(positions, int) and not isinstance(positions, bool):
            parts.append("nessun nuovo ingresso" if positions == 0
                         else f"max {positions} posizion{'e' if positions == 1 else 'i'}")
        note = v.get("note")
        if isinstance(note, str) and note.strip():
            note = note.strip()
            parts = [p for p in parts if p.lower() not in note.lower()] + [note]
        if not parts:
            parts = [f"{k}: {x}" for k, x in v.items() if x not in (None, "", [], {})]
        return ", ".join(parts) or None
    return str(v)


def _weights(details: dict) -> dict:
    for key in ("weights", "weights_pct"):
        w = details.get(key)
        if isinstance(w, dict) and w:
            return w
    return {}


async def _allocations(session: AsyncSession) -> dict[uuid.UUID, Decision]:
    """The latest approved / modified allocation decision of every portfolio."""
    out: dict[uuid.UUID, Decision] = {}
    for d in await session.scalars(
        select(Decision).where(Decision.kind == DecisionKind.allocation,
                               Decision.portfolio_id.is_not(None))
        .order_by(Decision.id)
    ):
        if _status(d) in APPROVALS:
            out[d.portfolio_id] = d
    return out


async def approved_by_portfolio(session: AsyncSession) -> list[PortfolioApproved]:
    approved = await approved_strategies(session)
    states = await strategy_states(session)
    allocations = await _allocations(session)
    agent_ids = {a.decision.agent_id for a in approved if a.decision is not None}
    agent_ids |= {d.agent_id for d in allocations.values()}
    names = dict((await session.execute(
        select(Agent.id, Agent.name).where(Agent.id.in_(agent_ids))
    )).all()) if agent_ids else {}

    def approver(d: Decision) -> str | None:
        by = (d.details or {}).get("by")
        return names.get(d.agent_id) or (by if isinstance(by, str) else None)

    groups: dict[uuid.UUID | None, list[tuple]] = defaultdict(list)
    portfolios: dict[uuid.UUID, Portfolio] = {}
    for a in approved:
        for p in a.portfolios or [None]:
            if p is not None:
                portfolios[p.id] = p
            groups[p.id if p is not None else None].append(a)

    out = []
    for pid, items in groups.items():
        p = portfolios.get(pid) if pid is not None else None
        alloc = allocations.get(pid) if pid is not None else None
        weights = _weights(alloc.details or {}) if alloc is not None else {}
        rows = []
        for a in items:
            d = a.decision
            state = states.get(a.ref)
            params = ({k: v for k, v in a.params.items() if k not in EXECUTION_KEYS}
                      if a.params is not None else None)
            rows.append(ApprovedStrategy(
                ref=a.ref, name=a.name,
                status=state.status if state else "approvata",
                type=a.type, params=params, timeframe=a.timeframe, symbols=a.symbols,
                limits=a.details.get("limits") or None,
                summary=d.summary if d is not None else None,
                reason=d.reason if d is not None else None,
                approved_at=a.approved_at,
                updated_at=d.created_at if d is not None else None,
                approver=approver(d) if d is not None else None,
                decision_id=d.id if d is not None else None,
                allocation=share_text(weights.get(a.ref)),
            ))
        rows.sort(key=lambda r: r.ref)
        out.append(PortfolioApproved(
            portfolio_id=pid, portfolio_name=p.name if p else None,
            portfolio_code=p.code if p else None,
            allocation=Allocation(
                ref=(alloc.details or {}).get("ref") if isinstance(
                    (alloc.details or {}).get("ref"), str) else None,
                decision_id=alloc.id, at=alloc.created_at, approver=approver(alloc),
                subject=alloc.subject, summary=alloc.summary,
            ) if alloc is not None else None,
            strategies=rows,
        ))
    out.sort(key=lambda g: (g.portfolio_id is None, g.portfolio_name or ""))
    return out

