"""What a strategy ref really is, to recognise a copy of a RIC-n or LAB-n strategy under another ref (a new STR-n, or
an approved one changed into it): the real-account gates (`ricerca.regole`, `lab.rules`) treat the copy as the
original, which needs the owner's yes.

`definizione` reads the CEO's `strategy` decisions of the ref as the signals do (`signals.service.definition`: params
also from the named backtest or the Quant's registration), from the decision that last defined its rules (an
`approvata`, or a `modificata` with its own params or backtest) to the newest one. An ended approval (sospesa,
revocata…) still says what the ref is."""

import json
import re
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.activity.models import Decision, DecisionKind
from smtrading.signals.service import APPROVALS, APPROVED, _ref, _status, definition

NOMI = re.compile(r"\b(?:RIC|LAB)-\d+\b")


@dataclass(frozen=True)
class Definizione:
    ref: str
    tipo: str | None
    params: dict | None  # None or empty: not said
    simboli: tuple[str, ...]
    timeframe: str | None
    dal: datetime | None  # when its rules were decided; None when they come from elsewhere than the CEO's decision
    nomi: frozenset[str]  # the RIC-n / LAB-n those decisions name


async def definizione(session: AsyncSession, ref: str) -> Definizione | None:
    a = await definition(session, ref)
    if a is None:
        return None
    chain: list[Decision] = []
    for d in await session.scalars(select(Decision).where(Decision.kind == DecisionKind.strategy).order_by(Decision.id)):
        if _ref(d) != ref or _status(d) not in APPROVALS:
            continue
        if _status(d) == APPROVED or _regole(d) or not chain:
            chain = []
        chain.append(d)
    text = " ".join(f"{d.subject or ''} {d.summary or ''} {d.reason or ''} {json.dumps(d.details, default=str)}"
                    for d in chain)
    return Definizione(ref, a.type, a.params, tuple(a.symbols), a.timeframe,
                       chain[0].created_at if chain and _regole(chain[0]) else None, frozenset(NOMI.findall(text)))


def _regole(d: Decision) -> bool:
    """The decision says its own rules."""
    return any((d.details or {}).get(k) for k in ("params", "backtest_id", "walk_forward_id"))
