"""What went wrong on the real-money portfolios in a period: the orders refused (by reason), the vetoes, the halts of
the openings, the emergency stops (kill switch, broker unreachable, account in reduce-only or disarmed) and the long
holes in the record of the accounts' values (a snapshot is written every 5 minutes, day and night: no row of any real
account for more than BUCO means the system was stopped)."""

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.activity.mapping import REJECT_CODE_TEXTS
from smtrading.activity.models import Activity, Decision, DecisionKind
from smtrading.engine.models import Order, OrderStatus
from smtrading.risk.models import EquitySnapshot, TradingHalt

BUCO = timedelta(minutes=30)
FERMI = ("kill_switch", "live.unreachable", "live.reduce_only", "live.disarmed")
MOTIVI = {**REJECT_CODE_TEXTS, "DAY_TRADE_LIMIT": "limite di operazioni in giornata raggiunto",
          "DUPLICATE_PROPOSAL": "proposta già eseguita", "INSUFFICIENT_FUNDS": "liquidità insufficiente",
          "PORTFOLIO_ARCHIVED": "portafoglio archiviato", "LIVE_NOT_ARMED": "conto reale non attivato",
          "LIVE_DRY_RUN": "conto reale in prova", "LIVE_CASH_LIMIT": "limite di liquidità del conto reale"}


async def guasti(session: AsyncSession, ids: list[UUID], names: dict[UUID, str], start: datetime,
                 end: datetime) -> dict[str, Any]:
    """{rifiuti: [{motivo, n}], rifiuti_totale, veti, blocchi: [{dal, al, portafoglio, motivo}],
    fermi: [{at, testo}], buchi: [{dal, al, minuti}]} of [start, end)."""
    rows = (await session.execute(
        select(Order.reject_code, func.count()).where(
            Order.portfolio_id.in_(ids), Order.status == OrderStatus.rejected, Order.created_at >= start,
            Order.created_at < end).group_by(Order.reject_code))).all()
    rifiuti = sorted(({"motivo": MOTIVI.get(code or "", code or "motivo non indicato"), "n": int(n)}
                      for code, n in rows), key=lambda r: (-r["n"], r["motivo"]))
    veti = int(await session.scalar(
        select(func.count()).select_from(Decision).where(
            Decision.kind == DecisionKind.veto, Decision.portfolio_id.in_(ids), Decision.created_at >= start,
            Decision.created_at < end)) or 0)
    halts = (await session.scalars(
        select(TradingHalt).where(
            or_(TradingHalt.scope == "global", TradingHalt.portfolio_id.in_(ids)), TradingHalt.set_at < end,
            or_(TradingHalt.cleared_at.is_(None), TradingHalt.cleared_at > start))
        .order_by(TradingHalt.set_at, TradingHalt.id))).all() if ids else []
    stops = (await session.scalars(
        select(Activity).where(
            Activity.type.in_(FERMI), Activity.ts >= start, Activity.ts < end,
            or_(Activity.portfolio_id.is_(None), Activity.portfolio_id.in_(ids)))
        .order_by(Activity.ts, Activity.id))).all() if ids else []
    stamps = (select(EquitySnapshot.ts.label("dal"),
                     func.lead(EquitySnapshot.ts).over(order_by=EquitySnapshot.ts).label("al"))
              .where(and_(EquitySnapshot.portfolio_id.in_(ids), EquitySnapshot.ts >= start,
                          EquitySnapshot.ts < end))).subquery()
    holes = (await session.execute(select(stamps.c.dal, stamps.c.al)
                                   .where(stamps.c.al - stamps.c.dal > BUCO).order_by(stamps.c.dal))).all()
    return {
        "rifiuti": rifiuti, "rifiuti_totale": sum(r["n"] for r in rifiuti), "veti": veti,
        "blocchi": [{"dal": h.set_at, "al": h.cleared_at,
                     "portafoglio": names.get(h.portfolio_id) if h.portfolio_id else None, "motivo": h.reason}
                    for h in halts],
        # a kill switch turned off is not a stop
        "fermi": [{"at": a.ts, "testo": a.summary} for a in stops
                  if a.type != "kill_switch" or (a.data or {}).get("on")],
        "buchi": [{"dal": dal, "al": al, "minuti": int((al - dal).total_seconds() // 60)} for dal, al in holes],
    }
