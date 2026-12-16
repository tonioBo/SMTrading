import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import ColumnElement, DateTime, ForeignKey, and_, case, func, select
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from smtrading.common.db import Base
from smtrading.instruments.models import Instrument
from smtrading.instruments.service import FRACTION_STEP
from smtrading.ledger.models import NUM


class Position(Base):
    """Projection of the ledger: signed qty, average price, realized P&L (instrument currency)."""

    __tablename__ = "positions"

    portfolio_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("portfolios.id"), primary_key=True
    )
    symbol: Mapped[str] = mapped_column(ForeignKey("instruments.symbol"), primary_key=True)
    qty: Mapped[Decimal] = mapped_column(NUM, default=Decimal(0))
    avg_price: Mapped[Decimal] = mapped_column(NUM, default=Decimal(0))
    realized_pnl: Mapped[Decimal] = mapped_column(NUM, default=Decimal(0))
    opened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


def holds_a_lot() -> ColumnElement[bool]:
    """SQL: the position holds at least one lot of its instrument. A residue below one lot
    (04/12, REA: 0.000000497 SPY left by a sell floored to the lot, worth 0.0004 $) is
    not an open position for the checks and counts (unprotected position, open
    positions of the agents and the portal summaries); it stays in the ledger, the
    valuation and the reconciliation, and `close_position` can still sell it where the
    broker carries it. The lot is `position_lot`'s: an EU position bought in hundredths
    on eToro (0.43 units) is a position."""
    raw = Instrument.lot_size
    lot_expr = case(*[(and_(Instrument.asset_class == ac, raw > step), step)
                      for ac, step in FRACTION_STEP.items()], else_=raw)
    lot = (select(lot_expr).where(Instrument.symbol == Position.symbol)
           .correlate(Position).scalar_subquery())
    return and_(Position.qty != 0, func.abs(Position.qty) >= func.coalesce(lot, 0))
