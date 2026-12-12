"""The lifecycle of lab strategies, from the CEO's `strategy` decisions on LAB-n refs
(`details.ref`, `details.status`; decisions by any other agent are ignored):

- ``sperimentale``: trades only in the Laboratorio, at most 5 at once (a 6th is ignored until
  the CEO re-decides it once a place is free);
- ``new``: usable on every test portfolio (``details.portfolios`` / the decision's portfolio);
- ``new_reale``: the CEO asks for the portfolios linked to a real account too (after the second period); it opens them
  only with the owner's yes in the portal (owner 12/12 23:20, `consensi.service`), until then it counts as ``new``;
- ``ritirata`` / ``respinta``: no new entries anywhere (exits always allowed)."""

import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.activity.models import Decision, DecisionKind
from smtrading.agents.models import Agent

EXPERIMENTAL, NEW, NEW_REALE = "sperimentale", "new", "new_reale"
RETIRED, REJECTED = "ritirata", "respinta"
STATUSES = frozenset({EXPERIMENTAL, NEW, NEW_REALE, RETIRED, REJECTED})
ACTIVE = frozenset({EXPERIMENTAL, NEW, NEW_REALE})
MAX_EXPERIMENTAL = 5
LAB_REF = re.compile(r"LAB-\d+")


def is_lab_ref(value: object) -> bool:
    return isinstance(value, str) and LAB_REF.fullmatch(value.strip()) is not None


@dataclass(frozen=True)
class StatusRow:
    ref: str
    status: str
    at: datetime
    portfolios: list[uuid.UUID] = field(default_factory=list)


@dataclass
class LabState:
    ref: str
    status: str
    since: datetime  # when the current status began
    portfolios: list[uuid.UUID] = field(default_factory=list)  # new/new_reale: where
    over_cap: bool = False  # a 6th sperimentale: ignored
    history: list[tuple[str, datetime]] = field(default_factory=list)

    @property
    def active(self) -> bool:
        return self.status in ACTIVE and not self.over_cap

    @property
    def real_asked(self) -> bool:
        """The CEO asks for the real accounts; the owner's yes is apart (`consensi.service`)."""
        return self.status == NEW_REALE

    def entered(self, status: str) -> datetime | None:
        """When the strategy last entered ``status`` (None: never)."""
        return next((at for s, at in reversed(self.history) if s == status), None)


def fold(rows: list[StatusRow]) -> dict[str, LabState]:
    """Rows oldest first; unknown statuses and non-LAB refs are ignored."""
    states: dict[str, LabState] = {}
    for r in rows:
        if not is_lab_ref(r.ref) or r.status not in STATUSES:
            continue
        prev = states.get(r.ref)
        if prev is not None and prev.status == r.status and not prev.over_cap:
            if r.portfolios:
                prev.portfolios = list(r.portfolios)
            continue
        over = False
        if r.status == EXPERIMENTAL:
            live = sum(1 for s in states.values()
                       if s.ref != r.ref and s.status == EXPERIMENTAL and not s.over_cap)
            over = live >= MAX_EXPERIMENTAL
        history = (prev.history if prev else []) + [(r.status, r.at)]
        states[r.ref] = LabState(
            r.ref, r.status, r.at,
            [] if r.status == EXPERIMENTAL else list(r.portfolios or (prev.portfolios if prev else [])),
            over, history)
    return states


def _uuid(v: object) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(v))
    except (ValueError, TypeError):
        return None


async def lab_lifecycle(session: AsyncSession) -> dict[str, LabState]:
    from smtrading.mcp.roles import role_of
    rows: list[StatusRow] = []
    for d, author in await session.execute(
        select(Decision, Agent.name).join(Agent, Agent.id == Decision.agent_id)
        .where(Decision.kind == DecisionKind.strategy,
               Decision.details["ref"].astext.like("LAB-%"))
        .order_by(Decision.id)
    ):
        if role_of(author) != "ceo":
            continue  # only the CEO decides a lab strategy's status
        det = d.details or {}
        status = str(det.get("status") or d.outcome or "").strip().lower()
        pids = [d.portfolio_id] if d.portfolio_id else []
        listed = det.get("portfolios")
        if isinstance(listed, list):
            pids += [u for u in map(_uuid, listed) if u is not None]
        rows.append(StatusRow(str(det.get("ref")).strip().upper(), status, d.created_at,
                              list(dict.fromkeys(pids))))
    return fold(rows)


__all__ = ["ACTIVE", "EXPERIMENTAL", "MAX_EXPERIMENTAL", "NEW", "NEW_REALE", "REJECTED",
           "RETIRED", "STATUSES", "LabState", "StatusRow", "fold", "is_lab_ref", "lab_lifecycle"]
