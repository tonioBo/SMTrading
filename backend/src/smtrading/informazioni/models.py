"""The tables of the five pieces of information (migration 0088). Each row keeps what the agents read and, for the
model's readings, the model, the prompt version and the seconds."""

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    SmallInteger,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from smtrading.common.db import Base


class NotaBanca(Base):
    """One document of the Fed or the ECB (statement, speech, testimony, interview, press conference) and the model's
    reading: tono falco | colomba | neutro, the rate decision if any, «cosa cambia per i mercati», what is new against
    the bank's previous document."""

    __tablename__ = "info_banche"
    __table_args__ = (
        UniqueConstraint("link", name="uq_info_banche_link"),
        CheckConstraint("banca in ('fed', 'bce')", name="ck_info_banche_banca"),
        CheckConstraint("esito is null or esito in ('ok', 'errore')", name="ck_info_banche_esito"),
        Index("ix_info_banche_pubblicato", "pubblicato_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    banca: Mapped[str] = mapped_column(String(8))
    tipo: Mapped[str] = mapped_column(String(16))
    titolo: Mapped[str] = mapped_column(String(500))
    link: Mapped[str] = mapped_column(String(1000))
    pubblicato_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    trovato_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    esito: Mapped[str | None] = mapped_column(String(8))
    tono: Mapped[str | None] = mapped_column(String(8))
    decisione: Mapped[str | None] = mapped_column(String(12))
    cosa_cambia: Mapped[str | None] = mapped_column(String(600))
    novita: Mapped[str | None] = mapped_column(String(400))
    tentativi: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    modello: Mapped[str | None] = mapped_column(String(128))
    versione: Mapped[str | None] = mapped_column(String(32))
    errore: Mapped[str | None] = mapped_column(String(300))
    seconds: Mapped[Decimal | None] = mapped_column(Numeric)
    letto_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EsitoMacro(Base):
    """A high-importance release of the economic calendar (ForexFactory, USD and EUR) and what came out: the value
    found in the news after the release (the model reads them, the code checks the number is in their text and
    compares it with the consensus)."""

    __tablename__ = "info_macro"
    __table_args__ = (
        UniqueConstraint("chiave", name="uq_info_macro_chiave"),
        CheckConstraint("esito in ('in_attesa', 'ok', 'non_trovato', 'errore')", name="ck_info_macro_esito"),
        Index("ix_info_macro_ora", "ora"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    chiave: Mapped[str] = mapped_column(String(300))
    evento: Mapped[str] = mapped_column(String(200))
    valuta: Mapped[str] = mapped_column(String(8))
    ora: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    consenso: Mapped[str | None] = mapped_column(String(32))
    precedente: Mapped[str | None] = mapped_column(String(32))
    esito: Mapped[str] = mapped_column(String(12), default="in_attesa", server_default="in_attesa")
    uscito: Mapped[str | None] = mapped_column(String(32))
    uscito_testo: Mapped[str | None] = mapped_column(String(64))
    rispetto_attese: Mapped[str | None] = mapped_column(String(8))
    pressione_tassi: Mapped[str | None] = mapped_column(String(8))
    lettura: Mapped[str | None] = mapped_column(String(300))
    news_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("news_items.id", ondelete="SET NULL"))
    tentativi: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    modello: Mapped[str | None] = mapped_column(String(128))
    versione: Mapped[str | None] = mapped_column(String(32))
    errore: Mapped[str | None] = mapped_column(String(300))
    seconds: Mapped[Decimal | None] = mapped_column(Numeric)
    letto_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class OperazioneInsider(Base):
    """One transaction of a SEC Form 4 (non-derivative table), read by code from the filing's XML: who, role, the
    transaction code (P purchase, S sale, A grant, M exercise, F tax, G gift…), shares, price, owned after, the
    10b5-1 plan flag."""

    __tablename__ = "info_insider"
    __table_args__ = (
        UniqueConstraint("chiave", name="uq_info_insider_chiave"),
        Index("ix_info_insider_simbolo_data", "simbolo", "data"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    chiave: Mapped[str] = mapped_column(String(120))
    simbolo: Mapped[str] = mapped_column(String(32))
    persona: Mapped[str] = mapped_column(String(200))
    ruolo: Mapped[str | None] = mapped_column(String(200))
    data: Mapped[date] = mapped_column(Date)
    depositato: Mapped[date | None] = mapped_column(Date)
    codice: Mapped[str] = mapped_column(String(4))
    acquisito: Mapped[bool | None] = mapped_column(Boolean)
    azioni: Mapped[Decimal | None] = mapped_column(Numeric)
    prezzo: Mapped[Decimal | None] = mapped_column(Numeric)
    dopo: Mapped[Decimal | None] = mapped_column(Numeric)
    piano_10b5_1: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    titolo_strumento: Mapped[str | None] = mapped_column(String(200))
    link: Mapped[str] = mapped_column(String(1000))
    letto_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Legame(Base):
    """A company named as supplier, customer or competitor of `simbolo` in its latest annual report (10-K / 20-F),
    read by the model (each name checked in the text); `legato` its ticker when found in SEC's list, else null."""

    __tablename__ = "info_legami"
    __table_args__ = (
        UniqueConstraint("simbolo", "relazione", "nome", name="uq_info_legami"),
        CheckConstraint("relazione in ('fornitore', 'cliente', 'concorrente')", name="ck_info_legami_relazione"),
        Index("ix_info_legami_legato", "legato"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    simbolo: Mapped[str] = mapped_column(String(32))
    relazione: Mapped[str] = mapped_column(String(12))
    nome: Mapped[str] = mapped_column(String(200))
    legato: Mapped[str | None] = mapped_column(String(32))
    documento: Mapped[str] = mapped_column(String(1000))
    data_documento: Mapped[date | None] = mapped_column(Date)
    letto_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LetturaLegami(Base):
    """The annual report read for `simbolo` (one row per document): the job reads a symbol's report once."""

    __tablename__ = "info_legami_letture"

    simbolo: Mapped[str] = mapped_column(String(32), primary_key=True)
    documento: Mapped[str] = mapped_column(String(1000))
    esito: Mapped[str] = mapped_column(String(8))
    nomi: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    # reads of this document: an invalid answer is tried once more the next day (`job.TENTATIVI`)
    tentativi: Mapped[int] = mapped_column(SmallInteger, default=1, server_default="1")
    modello: Mapped[str | None] = mapped_column(String(128))
    errore: Mapped[str | None] = mapped_column(String(300))
    seconds: Mapped[Decimal | None] = mapped_column(Numeric)
    letto_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class VoceNotizia(Base):
    """The model's reading of a news item that looks like a rumour (`voci.sospetta`): non_confermata true for an
    unconfirmed report, a leak or a pump attempt. Items that do not look like one have no row."""

    __tablename__ = "info_voci"
    __table_args__ = (
        CheckConstraint("esito in ('ok', 'errore')", name="ck_info_voci_esito"),
    )

    news_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("news_items.id", ondelete="CASCADE"),
                                         primary_key=True)
    esito: Mapped[str] = mapped_column(String(8))
    non_confermata: Mapped[bool | None] = mapped_column(Boolean)
    motivo: Mapped[str | None] = mapped_column(String(300))
    modello: Mapped[str | None] = mapped_column(String(128))
    versione: Mapped[str | None] = mapped_column(String(32))
    errore: Mapped[str | None] = mapped_column(String(300))
    seconds: Mapped[Decimal | None] = mapped_column(Numeric)
    # reads: an invalid answer is tried once more the next day (`job.TENTATIVI`)
    tentativi: Mapped[int] = mapped_column(SmallInteger, default=1, server_default="1")
    letto_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
