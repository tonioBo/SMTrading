"""`document_cards` (migration 0079, uso 6, spec 2026-12-11-documenti-societari-design): one card per official
document read by the local model, read once: unique on (fonte, chiave) — the EDGAR link of the primary document, the
press release's link — whatever the model or the prompt version.

`esito` ok | errore (an answer that could not be read: kept so it is not asked again, never given to the agents).
`scheda` (JSONB, ok only): {fatti_chiave: [{testo, numeri}], fatti_scartati, impatto, motivo,
segnali_allarme: [{tipo, fonte: regola | modello, citazione?, voce?}]}; with PDFs also allegati and letti_da_immagine
(`schede`); `impatto` is repeated as a column for the
filters."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    Index,
    Numeric,
    SmallInteger,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from smtrading.common.db import Base

ESITI = ("ok", "errore")
IMPATTI = ("positivo", "negativo", "neutro")


class DocumentCard(Base):
    __tablename__ = "document_cards"
    __table_args__ = (
        UniqueConstraint("fonte", "chiave", name="uq_document_cards_fonte_chiave"),
        CheckConstraint("esito in ('ok', 'errore')", name="ck_document_cards_esito"),
        CheckConstraint("impatto is null or impatto in ('positivo', 'negativo', 'neutro')",
                        name="ck_document_cards_impatto"),
        Index("ix_document_cards_simbolo_data", "simbolo", "data"),
        Index("ix_document_cards_letto_at", "letto_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    simbolo: Mapped[str] = mapped_column(String(32))
    fonte: Mapped[str] = mapped_column(String(32))
    chiave: Mapped[str] = mapped_column(String(500))
    tipo: Mapped[str] = mapped_column(String(16))
    voci: Mapped[list[Any] | None] = mapped_column(JSONB)
    titolo: Mapped[str | None] = mapped_column(String(500))
    data: Mapped[date] = mapped_column(Date)
    link: Mapped[str] = mapped_column(String(500))
    esito: Mapped[str] = mapped_column(String(8))
    impatto: Mapped[str | None] = mapped_column(String(16))
    scheda: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    errore: Mapped[str | None] = mapped_column(String(300))
    modello: Mapped[str] = mapped_column(String(128))
    versione: Mapped[str] = mapped_column(String(96))
    parti: Mapped[int | None] = mapped_column(SmallInteger)
    secondi: Mapped[Decimal | None] = mapped_column(Numeric)
    letto_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
