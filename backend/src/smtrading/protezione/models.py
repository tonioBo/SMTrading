"""`testi_sospetti` (migration 0092): the texts withheld from the agents, one row per fingerprint of the headline (or
of the text when there is none). `da`: found by the patterns (schema), by the local model (modello) or by both;
`news_id` the news item, when it is one of `news_items`. Found there by the patterns, its headline is withheld in every
tool until `bloccata_fino`, for the sources that had it (`fonti`) and the little known ones; the model alone blocks
nothing. `liberato_at` / `liberato_da`: released by the owner, for the text written here only. `volte` / `strumento` / `trattenuto_at`: how often an agent's answer had it, the last tool and time;
`avvisato_at`: told in the daily notice. `titolo` and `estratto` are the raw text: for the owner's page only."""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from smtrading.common.db import Base


class TestoSospetto(Base):
    __tablename__ = "testi_sospetti"
    __test__ = False  # not a pytest class
    __table_args__ = (
        CheckConstraint("da in ('schema', 'modello', 'entrambi')", name="ck_testi_sospetti_da"),
        Index("ix_testi_sospetti_trovato_at", "trovato_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    impronta: Mapped[str] = mapped_column(String(64), unique=True)
    news_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("news_items.id", ondelete="SET NULL"))
    da: Mapped[str] = mapped_column(String(8))
    motivi: Mapped[list[str]] = mapped_column(ARRAY(String(32)), default=list, server_default=text("'{}'"))
    titolo: Mapped[str | None] = mapped_column(String(1000))
    estratto: Mapped[str | None] = mapped_column(Text)
    fonte: Mapped[str | None] = mapped_column(String(200))
    link: Mapped[str | None] = mapped_column(String(2000))
    simboli: Mapped[list[str]] = mapped_column(ARRAY(String(32)), default=list, server_default=text("'{}'"))
    pubblicata_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    trovato_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    strumento: Mapped[str | None] = mapped_column(String(64))
    volte: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    trattenuto_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    avvisato_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fonti: Mapped[list[str]] = mapped_column(ARRAY(String(200)), default=list, server_default=text("'{}'"))
    bloccata_fino: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    liberato_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    liberato_da: Mapped[str | None] = mapped_column(String(200))
