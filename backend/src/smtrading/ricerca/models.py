"""Tables of the «Ricerca notturna» (migration 0084).

- `ricerca_notti`: one row per night (the Rome date it started): counts, seconds, warnings, state.
- `ricerca_famiglie`: one row per family (recipe × universe): its cumulative tries for the Deflated Sharpe (count,
  sum and sum of squares of their annual Sharpe), its latest verdict (non_funziona | candidata | insufficiente) and
  when it was last tried; suggested families (`suggerita_da`) wait here too.
- `ricerca_prove`: one row per tried grid point (pruned after PRUNE_GIORNI days).
- `ricerca_candidate`: the candidates (ref RIC-n), their state in_attesa | in_prova | proposta | ritirata | scaduta,
  the hidden test portfolio, the out-of-sample numbers and checks, the live criteria. `reale_dal` is no longer read
  nor written: the owner's yes for the real accounts is in `consensi_reali` (owner decision 12/12 23:20)."""

import uuid
from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Identity,
    Index,
    Integer,
    Sequence,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from smtrading.common.db import Base

RIC_SEQ = Sequence("ricerca_candidate_seq")
IN_ATTESA, IN_PROVA, PROPOSTA, RITIRATA, SCADUTA = "in_attesa", "in_prova", "proposta", "ritirata", "scaduta"
STATI = (IN_ATTESA, IN_PROVA, PROPOSTA, RITIRATA, SCADUTA)
VIVE = (IN_ATTESA, IN_PROVA, PROPOSTA)
NOTTE_STATI = ("in_corso", "completata", "interrotta")
NON_FUNZIONA, CANDIDATA, INSUFFICIENTE = "non_funziona", "candidata", "insufficiente"
VERDETTI = (NON_FUNZIONA, CANDIDATA, INSUFFICIENTE)


async def nuova_ref(session: AsyncSession) -> str:
    return f"RIC-{await session.scalar(RIC_SEQ.next_value())}"


class RicercaNotte(Base):
    __tablename__ = "ricerca_notti"
    __table_args__ = (CheckConstraint("stato IN ('in_corso', 'completata', 'interrotta')",
                                      name="ck_ricerca_notti_stato"),)

    notte: Mapped[date] = mapped_column(Date, primary_key=True)
    inizio: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    fine: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stato: Mapped[str] = mapped_column(String(16))
    famiglie: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    combinazioni: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    candidate: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    scartate: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    secondi: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    processi: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    avvisi: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")


class RicercaFamiglia(Base):
    __tablename__ = "ricerca_famiglie"
    __table_args__ = (CheckConstraint("verdetto IS NULL OR verdetto IN ('non_funziona', 'candidata', "
                                      "'insufficiente')", name="ck_ricerca_famiglie_verdetto"),)

    chiave: Mapped[str] = mapped_column(String(200), primary_key=True)
    tipo: Mapped[str] = mapped_column(String(16))
    strategia: Mapped[str] = mapped_column(String(64))
    nome: Mapped[str] = mapped_column(String(300), default="", server_default="")
    ricetta: Mapped[dict] = mapped_column(JSONB, default=dict)
    simboli: Mapped[list] = mapped_column(JSONB, default=list)
    valuta: Mapped[str] = mapped_column(String(16), default="", server_default="")
    portafoglio_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    genitore_ref: Mapped[str | None] = mapped_column(String(64))
    prove_totali: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    somma_sharpe: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    somma_sharpe2: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    verdetto: Mapped[str | None] = mapped_column(String(16))
    motivo: Mapped[str | None] = mapped_column(Text)
    verdetto_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ultima_notte: Mapped[date | None] = mapped_column(Date)
    suggerita_da: Mapped[str | None] = mapped_column(String(128))
    nota: Mapped[str | None] = mapped_column(Text)
    creata_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RicercaProva(Base):
    __tablename__ = "ricerca_prove"
    __table_args__ = (Index("ix_ricerca_prove_notte", "notte"),
                      Index("ix_ricerca_prove_famiglia", "famiglia"))

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    notte: Mapped[date] = mapped_column(Date)
    famiglia: Mapped[str] = mapped_column(ForeignKey("ricerca_famiglie.chiave", ondelete="CASCADE"))
    passo: Mapped[str] = mapped_column(String(8))
    params: Mapped[dict] = mapped_column(JSONB)
    metriche: Mapped[dict] = mapped_column(JSONB)
    creata_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RicercaCandidata(Base):
    __tablename__ = "ricerca_candidate"
    __table_args__ = (
        CheckConstraint("stato IN ('in_attesa', 'in_prova', 'proposta', 'ritirata', 'scaduta')",
                        name="ck_ricerca_candidate_stato"),
        Index("ix_ricerca_candidate_stato", "stato"),
    )

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    ref: Mapped[str] = mapped_column(String(16), unique=True)
    famiglia: Mapped[str] = mapped_column(ForeignKey("ricerca_famiglie.chiave"))
    notte: Mapped[date] = mapped_column(Date)
    nome: Mapped[str] = mapped_column(String(300))
    descrizione: Mapped[str] = mapped_column(Text)
    strategia: Mapped[str] = mapped_column(String(64))
    params: Mapped[dict] = mapped_column(JSONB)
    simboli: Mapped[list] = mapped_column(JSONB)
    valuta: Mapped[str] = mapped_column(String(16))
    genitore_ref: Mapped[str | None] = mapped_column(String(64))
    origine_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    metriche: Mapped[dict] = mapped_column(JSONB)
    controlli: Mapped[dict] = mapped_column(JSONB)
    dsr: Mapped[float] = mapped_column(Float)
    stato: Mapped[str] = mapped_column(String(16))
    motivo: Mapped[str | None] = mapped_column(Text)
    portafoglio_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("portfolios.id"))
    in_attesa_dal: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    in_prova_dal: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    proposta_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approvata_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reale_dal: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    chiusa_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    criteri: Mapped[dict | None] = mapped_column(JSONB)
    aggiornata_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
