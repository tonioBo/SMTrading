"""`resoconti_mensili` (migration 0093): one row per month and kind (`parziale`: the month still running), replaced when
it is prepared again. `pdf` is deferred (the lists never load it); `sintesi` the few numbers the page shows, frozen
as in the PDF; `commento` {testo, fonte: modello | frasi fisse, esito, modello}."""

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    LargeBinary,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from smtrading.common.db import Base


class ResocontoMensile(Base):
    __tablename__ = "resoconti_mensili"
    __table_args__ = (
        UniqueConstraint("mese", "parziale", name="uq_resoconti_mensili_mese"),
        CheckConstraint("extract(day from mese) = 1", name="ck_resoconti_mensili_mese"),
        CheckConstraint("origine in ('programma', 'richiesta')", name="ck_resoconti_mensili_origine"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    mese: Mapped[date] = mapped_column(Date)  # the first day of the month
    parziale: Mapped[bool] = mapped_column(Boolean)
    fino_al: Mapped[date] = mapped_column(Date)
    origine: Mapped[str] = mapped_column(String(16))
    sintesi: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    commento: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    pdf: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    pdf_bytes: Mapped[int] = mapped_column(BigInteger)
    creato_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
