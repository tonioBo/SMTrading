"""Option contracts and option events (spec opzioni §3, §6).

- `option_contracts`: one row per contract instrument (`instruments.symbol`, class
  `us_option`), with the data of Alpaca's contract. `standard` is false for an adjusted
  contract (deliverable other than 100 shares of the underlying, or multiplier/size other
  than 100): never opened.
- `option_events`: what happened to a held contract (closed before expiry, expired,
  exercised, assigned, settled at intrinsic value), simulated (`sim`) or from the broker.
"""

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from smtrading.common.db import Base
from smtrading.ledger.models import NUM

EVENT_KINDS = ("close_before", "expire", "exercise", "assign", "cash_settle")
EVENT_SOURCES = ("sim", "broker")


class OptionContract(Base):
    __tablename__ = "option_contracts"
    __table_args__ = (
        CheckConstraint("\"right\" in ('call','put')", name="ck_option_contracts_right"),
        Index("ix_option_contracts_underlying_expiry", "underlying", "expiry"),
    )

    symbol: Mapped[str] = mapped_column(
        String(64), ForeignKey("instruments.symbol"), primary_key=True)
    underlying: Mapped[str] = mapped_column(String(64), ForeignKey("instruments.symbol"))
    root: Mapped[str] = mapped_column(String(8))
    expiry: Mapped[date] = mapped_column(Date)
    strike: Mapped[Decimal] = mapped_column(NUM)
    right: Mapped[str] = mapped_column(String(4))
    style: Mapped[str] = mapped_column(String(8), default="american")
    multiplier: Mapped[int] = mapped_column(Integer, default=100)
    standard: Mapped[bool] = mapped_column(Boolean, default=True)
    penny: Mapped[bool] = mapped_column(Boolean, default=False)
    broker_id: Mapped[str | None] = mapped_column(String(64))
    open_interest: Mapped[int | None] = mapped_column(Integer)
    oi_date: Mapped[date | None] = mapped_column(Date)
    tradable: Mapped[bool] = mapped_column(Boolean, default=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now())


class OptionEvent(Base):
    __tablename__ = "option_events"
    __table_args__ = (
        CheckConstraint(
            "kind in ('close_before','expire','exercise','assign','cash_settle')",
            name="ck_option_events_kind"),
        CheckConstraint("source in ('sim','broker')", name="ck_option_events_source"),
        Index("ix_option_events_portfolio_at", "portfolio_id", "at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    portfolio_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("portfolios.id"))
    symbol: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(16))
    contracts: Mapped[int] = mapped_column(Integer)
    strike: Mapped[Decimal] = mapped_column(NUM)
    underlying_price: Mapped[Decimal | None] = mapped_column(NUM)
    source: Mapped[str] = mapped_column(String(8), default="sim", server_default=text("'sim'"))
    broker_activity_id: Mapped[str | None] = mapped_column(String(128), unique=True)
    order_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    note: Mapped[str | None] = mapped_column(Text)
