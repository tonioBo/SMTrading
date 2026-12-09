"""`podcast_episodes` (migration 0075): one row per generated episode of the daily podcast (spec
2026-12-09-podcast-design.md). `stato` pronto (generated, not sent: an on-demand test) | inviato (queued on Telegram,
`outbox_id`) | errore (`errore` says why). `copione` the spoken segments [{tipo, testo}], `sommario` the written
caption, `audio` the MP3 (deferred: lists never load it; a few MB), `narrazione` which parts the local model wrote."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    Index,
    LargeBinary,
    Numeric,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from smtrading.common.db import Base

STATI = ("pronto", "inviato", "errore")
EDIZIONI = ("ita", "usa")


class PodcastEpisode(Base):
    __tablename__ = "podcast_episodes"
    __table_args__ = (
        CheckConstraint("stato in ('pronto', 'inviato', 'errore')", name="ck_podcast_episodes_stato"),
        CheckConstraint("edizione in ('ita', 'usa')", name="ck_podcast_episodes_edizione"),
        Index("ix_podcast_episodes_created_at", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    edizione: Mapped[str] = mapped_column(String(8))
    giorno: Mapped[date] = mapped_column(Date)
    stato: Mapped[str] = mapped_column(String(16))
    titolo: Mapped[str] = mapped_column(String(200))
    copione: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    sommario: Mapped[str] = mapped_column(Text, default="")
    narrazione: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    durata_s: Mapped[Decimal | None] = mapped_column(Numeric)
    segmenti_s: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    audio: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    audio_bytes: Mapped[int | None] = mapped_column(BigInteger)
    errore: Mapped[str | None] = mapped_column(String(500))
    origine: Mapped[str] = mapped_column(String(16))  # programma | richiesta
    outbox_id: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
