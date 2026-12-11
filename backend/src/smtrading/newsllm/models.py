"""`news_classifications` (migration 0073): one row per news item and version (prompt version + model) of the
local model's reading. `esito` ok | errore (an answer that could not be read: kept so it is not asked again every
round, never given to the lab). `simbolo_modello` is what the model named (free), `simbolo` the symbol verified in
code (`rules.verify_symbol`; null: none). `avviso`: the sentinel's outcome on a grave row (inviato: an alert sent at
`avvisato_at`; in_riepilogo: waiting for the next round's summary; riepilogato: told in a summary) and `avviso_per`
which case (migration 0074): portafoglio (held on a real-money account) | osservazione (in watch there).

Migration 0079 (the enriched reading, spec 2026-12-10): `riassunto`, `titoli` [{simbolo, ruolo, direzione}] (verified,
the principale first), `simboli` (their symbols), `titoli_scartati`, `corrente` (the latest `ok` row of the news item:
what the agents, the sentinel, the podcast and the GPU page read; an error never takes its place). `NewsText` the
provider's text (legal API fields only), `NewsFact` / `NewsFactMember` the same fact told by several sources."""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from smtrading.common.db import Base

ESITI = ("ok", "errore")
AVVISI = ("inviato", "in_riepilogo", "riepilogato")
AVVISO_PER = ("portafoglio", "osservazione", "indiretto")
TESTO_FONTI = ("summary", "content")
COME = ("primo", "titolo", "simili", "modello")


class NewsClassification(Base):
    __tablename__ = "news_classifications"
    __table_args__ = (
        UniqueConstraint("news_id", "version", name="uq_news_classifications_news_version"),
        CheckConstraint("esito in ('ok', 'errore')", name="ck_news_classifications_esito"),
        CheckConstraint("avviso is null or avviso in ('inviato', 'in_riepilogo', 'riepilogato')",
                        name="ck_news_classifications_avviso"),
        CheckConstraint("avviso_per is null or avviso_per in ('portafoglio', 'osservazione', 'indiretto')",
                        name="ck_news_classifications_avviso_per"),
        Index("ix_news_classifications_classified_at", "classified_at"),
        Index("ix_news_classifications_version_simbolo", "version", "simbolo"),
        Index("uq_news_classifications_corrente", "news_id", unique=True, postgresql_where=text("corrente")),
        Index("ix_news_classifications_simboli", "simboli", postgresql_using="gin"),
        Index("ix_news_classifications_corrente_simbolo", "simbolo", postgresql_where=text("corrente")),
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
    riassunto: Mapped[str | None] = mapped_column(String(240))
    titoli: Mapped[list[dict] | None] = mapped_column(JSONB)
    simboli: Mapped[list[str]] = mapped_column(ARRAY(String(32)), default=list, server_default=text("'{}'"))
    titoli_scartati: Mapped[int | None] = mapped_column(SmallInteger)
    corrente: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))


class NewsText(Base):
    __tablename__ = "news_testi"
    __table_args__ = (CheckConstraint("fonte in ('summary', 'content')", name="ck_news_testi_fonte"),)

    news_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("news_items.id", ondelete="CASCADE"),
                                         primary_key=True)
    testo: Mapped[str] = mapped_column(String(4000))
    fonte: Mapped[str] = mapped_column(String(16))
    provider: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class NewsFact(Base):
    __tablename__ = "news_fatti"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    simbolo: Mapped[str | None] = mapped_column(String(32))
    primo_news_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("news_items.id", ondelete="SET NULL"))
    prima_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ultima_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    n_fonti: Mapped[int] = mapped_column(Integer, default=1, server_default=text("1"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class NewsFactMember(Base):
    __tablename__ = "news_fatto_membri"
    __table_args__ = (
        CheckConstraint("come in ('primo', 'titolo', 'simili', 'modello')", name="ck_news_fatto_membri_come"),
        Index("ix_news_fatto_membri_fatto", "fatto_id"),
        Index("ix_news_fatto_membri_chiave", "chiave", "published_at"),
        Index("ix_news_fatto_membri_simbolo", "simbolo", "published_at"),
    )

    news_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("news_items.id", ondelete="CASCADE"),
                                         primary_key=True)
    fatto_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("news_fatti.id", ondelete="CASCADE"))
    chiave: Mapped[str] = mapped_column(String(64))
    simbolo: Mapped[str | None] = mapped_column(String(32))
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    come: Mapped[str] = mapped_column(String(8))
