"""Table of the owner's yes for real money (migration 0086)."""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Identity,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from smtrading.common.db import Base


class ConsensoReale(Base):
    """One request to trade on the real accounts: the strategy (RIC-n or LAB-n), the approval it belongs to
    (`ciclo_dal`: when that approval began; a new one is a new row) and the owner's answer. The yes holds while `si_at`
    is set and `no_at` is not; `importo_eur` is the most the strategy may have open on all the real portfolios together,
    written by him with the yes or changed later (`importo_at`, `importo_da`)."""

    __tablename__ = "consensi_reali"
    __table_args__ = (
        UniqueConstraint("ref", "ciclo_dal", name="uq_consensi_reali_ref_ciclo"),
        CheckConstraint("importo_eur > 0", name="ck_consensi_reali_importo"),
        CheckConstraint("si_at IS NULL OR importo_eur IS NOT NULL", name="ck_consensi_reali_si_importo"),
    )

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    ref: Mapped[str] = mapped_column(String(16))
    ciclo_dal: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    chiesto_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    si_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    si_da: Mapped[str | None] = mapped_column(String(320))
    importo_eur: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    importo_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    importo_da: Mapped[str | None] = mapped_column(String(320))
    no_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    no_da: Mapped[str | None] = mapped_column(String(320))
