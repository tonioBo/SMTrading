"""Tables of the Laboratorio (migrations 0065, 0085)."""

import uuid
from datetime import date, datetime

from sqlalchemy import (
    CHAR,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Sequence,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from smtrading.common.db import Base

LAB_REF_SEQ = Sequence("lab_strategy_seq")


class LabStrategy(Base):
    """One frozen piece of strategy code (same SHA-256 = same strategy, never twice)."""

    __tablename__ = "lab_strategies"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    ref: Mapped[str] = mapped_column(String(16), unique=True)
    agent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agents.id", ondelete="SET NULL"))
    code: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(CHAR(64), unique=True)
    declaration: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    holdout_backtest_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("backtests.id", ondelete="SET NULL"))
    last_backtest_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("backtests.id", ondelete="SET NULL"))


class LabSignal(Base):
    """The nightly signal of a lab strategy for one symbol and day."""

    __tablename__ = "lab_signals"

    ref: Mapped[str] = mapped_column(String(16), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    symbol: Mapped[str] = mapped_column(String(64), primary_key=True)
    signal: Mapped[str] = mapped_column(String(8))
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LabNight(Base):
    """How the nightly run of a lab strategy went: ok, errore, gabbia_ferma."""

    __tablename__ = "lab_nights"

    ref: Mapped[str] = mapped_column(String(16), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    status: Mapped[str] = mapped_column(String(16))
    message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LabProva(Base):
    """The trial of a sperimentale lab strategy in its own hidden portfolio (migration 0085): open while
    `finita_at` is null (one per ref); `stato_dal` is the lifecycle entry into «sperimentale» it belongs to."""

    __tablename__ = "lab_prove"
    __table_args__ = (Index("ux_lab_prove_aperta", "ref", unique=True,
                            postgresql_where=text("finita_at IS NULL")),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ref: Mapped[str] = mapped_column(String(16), index=True)
    portfolio_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("portfolios.id", ondelete="CASCADE"), unique=True)
    stato_dal: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    iniziata_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finita_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    motivo: Mapped[str | None] = mapped_column(Text)
    archiviata_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
