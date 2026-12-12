"""The real-account gate of the Ricerca notturna's strategies, applied by SMTrading whatever the agents' instructions
say. An agent's entry (a buy, not reduce-only) on a portfolio linked to a real account is refused:

- for a RIC ref, until that candidate passed its second period (`reale_dal`, set by `giudizio`); unknown RIC refs
  never;
- for an approved strategy whose latest CEO decision is a «modificata» that adopts a Ricerca candidate tuning it
  (owner decision 12/12: a tuning goes through exactly the same two periods as a new strategy): the modificata came
  after the candidate entered the waiting list and has the candidate's parameters or names its ref, until that
  candidate passed its second period.

Simulated portfolios: no check here. Exits are never checked."""

import json
import re
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.activity.models import Decision
from smtrading.backtest import strategies
from smtrading.common.errors import ErrorCode, SMTError
from smtrading.lab.rules import _real
from smtrading.portfolios.models import Portfolio
from smtrading.ricerca.models import SCADUTA, RicercaCandidata
from smtrading.signals.service import EXECUTION_KEYS, MODIFIED, STATUS_DECISIONS

RIC_REF = re.compile(r"^RIC-\d+$")
REALE_DOPO_SECONDO_PERIODO = "Sul conto reale una strategia della Ricerca notturna solo dopo il secondo periodo"


def _norm(strategia: str, params: dict | None) -> dict | None:
    if not isinstance(params, dict):
        return None
    try:
        return strategies.validate_params(strategia, {k: v for k, v in params.items() if k not in EXECUTION_KEYS})
    except SMTError:
        return None


async def adottata(session: AsyncSession, ref: str) -> tuple[RicercaCandidata, datetime] | None:
    """The Ricerca candidate (not past its second period) that the latest CEO decision on `ref` adopts as a
    «modificata», with that decision's time; None otherwise."""
    cands = list(await session.scalars(select(RicercaCandidata).where(
        RicercaCandidata.genitore_ref == ref, RicercaCandidata.stato != SCADUTA)))
    if not cands:
        return None
    latest = await session.scalar(select(Decision).where(
        Decision.kind == "strategy", Decision.details["ref"].astext == ref,
        Decision.details["status"].astext.in_(sorted(STATUS_DECISIONS))).order_by(Decision.id.desc()).limit(1))
    if latest is None or (latest.details or {}).get("status") != MODIFIED:
        return None
    det = latest.details or {}
    text = f"{latest.summary or ''} {json.dumps(det, default=str)}"
    for c in sorted(cands, key=lambda c: c.id, reverse=True):
        if c.in_attesa_dal is not None and latest.created_at is not None and latest.created_at < c.in_attesa_dal:
            continue
        named = re.search(rf"\b{re.escape(c.ref)}\b", text) is not None
        same = _norm(c.strategia, det.get("params")) is not None and \
            _norm(c.strategia, det.get("params")) == _norm(c.strategia, c.params)
        if named or same:
            return c, latest.created_at
    return None


async def check_ricerca_entry(session: AsyncSession, portfolio: Portfolio, client_order_id: str | None) -> None:
    from smtrading.strategies.attribution import strategy_of_client_order_id
    raw = await strategy_of_client_order_id(session, portfolio.id, client_order_id)
    ref = raw.strip().upper() if isinstance(raw, str) else None
    if ref is None or not await _real(session, portfolio):
        return
    if RIC_REF.match(ref):
        reale = await session.scalar(select(RicercaCandidata.reale_dal).where(RicercaCandidata.ref == ref))
        if reale is None:
            raise SMTError(ErrorCode.FORBIDDEN, REALE_DOPO_SECONDO_PERIODO,
                           {"strategy": ref, "portfolio_id": str(portfolio.id)})
        return
    found = await adottata(session, ref)
    if found is not None and found[0].reale_dal is None:
        c = found[0]
        raise SMTError(ErrorCode.FORBIDDEN,
                       f"{REALE_DOPO_SECONDO_PERIODO}: {ref} è modificata con la messa a punto {c.ref}, che non ha "
                       "ancora finito il secondo periodo",
                       {"strategy": ref, "ricerca": c.ref, "portfolio_id": str(portfolio.id)})
