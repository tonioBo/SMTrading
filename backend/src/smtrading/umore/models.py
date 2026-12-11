"""`social_posts`: one row per public post and symbol (migration 0079). Only what the mood needs: the source, the
symbol, the post's fingerprint (sha256 of «source|id at the source», never the id itself), a short excerpt without
handles or links, the post's time and the reading time; then the local model's reading (tono, argomento, voce, spam,
esito, model, prompt version, seconds). Never the author, nor anything that leads to a person. Rows older than
`job.KEEP_DAYS` are deleted."""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Index,
    Numeric,
    SmallInteger,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from smtrading.common.db import Base


class SocialPost(Base):
    __tablename__ = "social_posts"
    __table_args__ = (
        UniqueConstraint("fonte", "impronta", "simbolo", name="uq_social_posts_fonte_impronta_simbolo"),
        CheckConstraint("esito is null or esito in ('ok', 'errore')", name="ck_social_posts_esito"),
        CheckConstraint("tono is null or tono between -2 and 2", name="ck_social_posts_tono"),
        Index("ix_social_posts_simbolo_postato", "simbolo", "postato_at"),
        Index("ix_social_posts_da_leggere", "letto_at", postgresql_where="esito is null"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    fonte: Mapped[str] = mapped_column(String(32))
    simbolo: Mapped[str] = mapped_column(String(32))
    impronta: Mapped[str] = mapped_column(String(64))
    estratto: Mapped[str] = mapped_column(String(300))
    postato_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    letto_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    esito: Mapped[str | None] = mapped_column(String(8))
    tono: Mapped[int | None] = mapped_column(SmallInteger)
    argomento: Mapped[str | None] = mapped_column(String(32))
    voce: Mapped[bool | None] = mapped_column(Boolean)
    spam: Mapped[bool | None] = mapped_column(Boolean)
    modello: Mapped[str | None] = mapped_column(String(128))
    versione: Mapped[str | None] = mapped_column(String(32))
    errore: Mapped[str | None] = mapped_column(String(300))
    seconds: Mapped[Decimal | None] = mapped_column(Numeric)
    valutato_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
