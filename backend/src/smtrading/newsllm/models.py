"""`news_classifications` (migration 0073): one row per news item and version (prompt version + model) of the
local model's reading. `esito` ok | errore (an answer that could not be read: kept so it is not asked again every
round, never given to the lab). `simbolo_modello` is what the model named (free), `simbolo` the symbol verified in
code (`rules.verify_symbol`; null: none). `avviso`: the sentinel's outcome on a grave row (inviato: an alert sent at
`avvisato_at`; in_riepilogo: waiting for the next round's summary; riepilogato: told in a summary) and `avviso_per`
which case (migration 0074): portafoglio (held on a real-money account) | osservazione (in watch there)."""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    SmallInteger,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from smtrading.common.db import Base

ESITI = ("ok", "errore")
AVVISI = ("inviato", "in_riepilogo", "riepilogato")
AVVISO_PER = ("portafoglio", "osservazione")


class NewsClassification(Base):
    __tablename__ = "news_classifications"
    __table_args__ = (
        UniqueConstraint("news_id", "version", name="uq_news_classifications_news_version"),
        CheckConstraint("esito in ('ok', 'errore')", name="ck_news_classifications_esito"),
        CheckConstraint("avviso is null or avviso in ('inviato', 'in_riepilogo', 'riepilogato')",
                        name="ck_news_classifications_avviso"),
        CheckConstraint("avviso_per is null or avviso_per in ('portafoglio', 'osservazione')",
                        name="ck_news_classifications_avviso_per"),
        Index("ix_news_classifications_classified_at", "classified_at"),
        Index("ix_news_classifications_version_simbolo", "version", "simbolo"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    news_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("news_items.id", ondelete="CASCADE"))
    version: Mapped[str] = mapped_column(String(96))
    model: Mapped[str] = mapped_column(String(128))
    esito: Mapped[str] = mapped_column(String(8))
    simbolo_modello: Mapped[str | None] = mapped_column(String(32))
    simbolo: Mapped[str | None] = mapped_column(String(32))
    tipo: Mapped[str | None] = mapped_column(String(32))
    direzione: Mapped[str | None] = mapped_column(String(16))
    importanza: Mapped[int | None] = mapped_column(SmallInteger)
    grave_modello: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    grave_regola: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    motivo: Mapped[str | None] = mapped_column(String(200))
    errore: Mapped[str | None] = mapped_column(String(300))
    seconds: Mapped[Decimal | None] = mapped_column(Numeric)
    classified_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    avviso: Mapped[str | None] = mapped_column(String(16))
    avvisato_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    avviso_per: Mapped[str | None] = mapped_column(String(16))
