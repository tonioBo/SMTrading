"""Tables of the nightly snapshot for the Laboratorio (migration 0068, owner decision of 08/12/2026).

- `fundamentals_snapshots`: the fundamentals (Finnhub or Yahoo, `provider`) of every US and European stock, one row per trading day and
  symbol, with the time SMTrading read them (`collected_at`: the lab's `known_at`).
- `sestante_snapshots`: Sestante's answers (`get_forecast`, `get_regime`, `get_trend_status`) for the 300 stocks
  of the month, one row per day, symbol and tool, with the time of the answer (`answered_at`, null on error) and,
  since 0069, Sestante's `versione` of the answer, the fingerprint of the bars sent and the day's «storico 1d»
  version.
- `lab_snapshot_sets`: the fixed 300 of a month (highest mean close × volume before the month), never recomputed.

Kept forever: it is history that cannot be recovered later."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import CheckConstraint, Date, DateTime, Index, Integer, Numeric, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from smtrading.common.db import Base


class FundamentalsSnapshot(Base):
    __tablename__ = "fundamentals_snapshots"
    __table_args__ = (Index("ix_fundamentals_snapshots_symbol_day", "symbol", "day"),)

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    symbol: Mapped[str] = mapped_column(String(64), primary_key=True)
    provider: Mapped[str] = mapped_column(String(16))
    collected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    market_cap: Mapped[Decimal | None] = mapped_column(Numeric)
    pe: Mapped[Decimal | None] = mapped_column(Numeric)
    eps: Mapped[Decimal | None] = mapped_column(Numeric)
    dividend_yield: Mapped[Decimal | None] = mapped_column(Numeric)
    high_52w: Mapped[Decimal | None] = mapped_column(Numeric)
    low_52w: Mapped[Decimal | None] = mapped_column(Numeric)
    currency: Mapped[str | None] = mapped_column(String(16))
    extra: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


class SestanteSnapshot(Base):
    __tablename__ = "sestante_snapshots"
    __table_args__ = (
        CheckConstraint("status in ('ok', 'errore')", name="ck_sestante_snapshots_status"),
        Index("ix_sestante_snapshots_symbol_day", "symbol", "day"),
    )

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    symbol: Mapped[str] = mapped_column(String(64), primary_key=True)
    tool: Mapped[str] = mapped_column(String(16), primary_key=True)
    asked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(8))
    message: Mapped[str | None] = mapped_column(Text)
    answer: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # migration 0069 (Sestante's ask, posta 22 of 08/12): what the answer can be recomputed and checked from
    versione: Mapped[dict[str, Any] | None] = mapped_column(JSONB)  # Sestante's {strumento, codice, allenato_fino}
    http_status: Mapped[int | None] = mapped_column(Integer)  # Sestante's refusal (4xx/5xx), on error rows
    bars_n: Mapped[int | None] = mapped_column(Integer)
    bars_sha256: Mapped[str | None] = mapped_column(String(64))  # snapshot.bars_fingerprint of the bars sent
    storico_1d: Mapped[dict[str, Any] | None] = mapped_column(JSONB)  # {version, status} of the day's «storico 1d»


class SnapshotSet(Base):
    __tablename__ = "lab_snapshot_sets"

    month: Mapped[str] = mapped_column(String(7), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(64), primary_key=True)
    rank: Mapped[int] = mapped_column(Integer)
    dollar_volume: Mapped[Decimal | None] = mapped_column(Numeric)
