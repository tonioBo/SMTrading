"""`conference_calls` (migration 0079, to be renumbered at merge): one row per results call of a symbol, from the
request to the summary card (uso n. 8).

- `fonte`: manuale (the owner: portal API or CLI) | agente (request_call_summary) | sec_edgar (found by the job);
- `ingresso`: audio (an audio URL, transcribed by the ASR) | file (an audio file given to the CLI, already
  transcribed) | testo (a transcript pasted) | testo_url (the URL of a transcript: HTML, text or PDF);
- `stato`: in_coda (waiting or being worked on) | pronta (card ready) | errore (given up: `errore` says why);
- `trascrizione` stays once read (a failed summary never transcribes again), `trascrizione_da`: asr | testo;
- `chiave`: sha256 of the symbol and the URL or the text, so the same call is never queued twice;
- `tentativi`: the summary's failed answers (an unreachable PC does not count), at most `servizio.MAX_TENTATIVI`."""

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    Index,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from smtrading.common.db import Base

FONTI = ("manuale", "agente", "sec_edgar")
INGRESSI = ("audio", "file", "testo", "testo_url")
STATI = ("in_coda", "pronta", "errore")


class ConferenceCall(Base):
    __tablename__ = "conference_calls"
    __table_args__ = (
        UniqueConstraint("chiave", name="uq_conference_calls_chiave"),
        CheckConstraint("fonte in ('manuale', 'agente', 'sec_edgar')", name="ck_conference_calls_fonte"),
        CheckConstraint("ingresso in ('audio', 'file', 'testo', 'testo_url')", name="ck_conference_calls_ingresso"),
        CheckConstraint("stato in ('in_coda', 'pronta', 'errore')", name="ck_conference_calls_stato"),
        Index("ix_conference_calls_symbol_creata", "symbol", "creata_at"),
        Index("ix_conference_calls_stato", "stato"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    symbol: Mapped[str] = mapped_column(String(32))
    periodo: Mapped[str | None] = mapped_column(String(16))
    data_call: Mapped[date | None] = mapped_column(Date)
    fonte: Mapped[str] = mapped_column(String(16))
    ingresso: Mapped[str] = mapped_column(String(16))
    origine_url: Mapped[str | None] = mapped_column(String(2000))
    chiave: Mapped[str] = mapped_column(String(64))
    stato: Mapped[str] = mapped_column(String(16), default="in_coda", server_default=text("'in_coda'"))
    tentativi: Mapped[int] = mapped_column(SmallInteger, default=0, server_default=text("0"))
    errore: Mapped[str | None] = mapped_column(String(300))
    trascrizione: Mapped[str | None] = mapped_column(Text)
    trascrizione_da: Mapped[str | None] = mapped_column(String(8))
    modello_asr: Mapped[str | None] = mapped_column(String(128))
    modello_llm: Mapped[str | None] = mapped_column(String(128))
    scheda: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    richiesta_da: Mapped[str | None] = mapped_column(String(200))
    creata_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    aggiornata_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    trascritta_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    riassunta_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
