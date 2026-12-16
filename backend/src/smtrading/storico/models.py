"""«Storico dei prezzi»: the price history SMTrading keeps in its own database (spec
2026-12-02-smtrading-storico-prezzi-design.md).

- `price_ticks`: every quote the router accepted (quality guard passed) and every stream quote written to the quote cache,
  without consecutive duplicates; split by month (`price_ticks_yYYYYmMM`, plus `price_ticks_default`).
- `bars_1m`: 1-minute bars, from the providers (router answers, the price stream, the backfill) or built from the ticks
  (`provider = "ticks"`, no volume); split by month.
- `bars_1d`: daily bars, keyed by the trading day (`day` = UTC date of ts + 12 h: providers stamp a day with different
  midnights); split by year.
- `price_coverage`: the time ranges for which the stored provider bars of a symbol are complete (what the router may
  serve from the database).
- `price_backfill`: the backfill state per symbol and kind (resumable).
- `storico_sends`: the «storico» files sent to Sestante, one per kind and day (prices and, since 04/12, the kept
  data of `storico.dati_models`).

Partitions are not mapped: `is_partition_table` tells them apart (migrations comparison, autogenerate)."""

import re
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    Index,
    Integer,
    Numeric,
    PrimaryKeyConstraint,
    String,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from smtrading.common.db import Base

PARTITIONED = ("price_ticks", "bars_1m", "bars_1d")
# indexes created by the migrations only (expression indexes: never compared by autogenerate)
MIGRATION_ONLY_INDEXES = frozenset({"ix_news_items_title_fts"})
_PARTITION = re.compile(r"^(price_ticks|bars_1m|bars_1d)_(y\d{4}(m\d{2})?|default)$")
KINDS = ("1m", "1d")


def is_partition_table(name: str | None) -> bool:
    return bool(name) and _PARTITION.match(name or "") is not None


def include_object(obj, name, type_, reflected, compare_to) -> bool:
    """Alembic: the partitions (and their indexes) are created by the migration and the worker, never by autogenerate."""
    if type_ == "table":
        return not is_partition_table(name)
    if type_ == "index" and name in MIGRATION_ONLY_INDEXES:
        return False
    table = getattr(obj, "table", None)
    return not is_partition_table(getattr(table, "name", None))


class PriceTick(Base):
    __tablename__ = "price_ticks"
    __table_args__ = (
        PrimaryKeyConstraint("symbol", "ts", name="pk_price_ticks"),
        Index("ix_price_ticks_ts", "ts", postgresql_using="brin"),
        {"postgresql_partition_by": "RANGE (ts)"},
    )

    symbol: Mapped[str] = mapped_column(String(32))
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    bid: Mapped[Decimal | None] = mapped_column(Numeric)
    ask: Mapped[Decimal | None] = mapped_column(Numeric)
    last: Mapped[Decimal | None] = mapped_column(Numeric)
    volume: Mapped[Decimal | None] = mapped_column(Numeric)
    provider: Mapped[str] = mapped_column(String(32))


class Bar1m(Base):
    __tablename__ = "bars_1m"
    __table_args__ = (
        PrimaryKeyConstraint("symbol", "ts", name="pk_bars_1m"),
        Index("ix_bars_1m_ts", "ts", postgresql_using="brin"),
        {"postgresql_partition_by": "RANGE (ts)"},
    )

    symbol: Mapped[str] = mapped_column(String(32))
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    open: Mapped[Decimal] = mapped_column(Numeric)
    high: Mapped[Decimal] = mapped_column(Numeric)
    low: Mapped[Decimal] = mapped_column(Numeric)
    close: Mapped[Decimal] = mapped_column(Numeric)
    volume: Mapped[Decimal | None] = mapped_column(Numeric)
    provider: Mapped[str] = mapped_column(String(32))


class Bar1d(Base):
    __tablename__ = "bars_1d"
    __table_args__ = (
        PrimaryKeyConstraint("symbol", "day", name="pk_bars_1d"),
        Index("ix_bars_1d_day", "day"),  # migration 0087: built per partition, concurrently
        {"postgresql_partition_by": "RANGE (day)"},
    )

    symbol: Mapped[str] = mapped_column(String(32))
    day: Mapped[date] = mapped_column(Date)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    open: Mapped[Decimal] = mapped_column(Numeric)
    high: Mapped[Decimal] = mapped_column(Numeric)
    low: Mapped[Decimal] = mapped_column(Numeric)
    close: Mapped[Decimal] = mapped_column(Numeric)
    volume: Mapped[Decimal | None] = mapped_column(Numeric)
    provider: Mapped[str] = mapped_column(String(32))


class PriceCoverage(Base):
    """[start_ts, end_ts): the stored provider bars of `symbol` / `kind` are complete there (intervals merged on
    write, never overlapping)."""

    __tablename__ = "price_coverage"
    __table_args__ = (
        CheckConstraint("kind in ('1m', '1d')", name="ck_price_coverage_kind"),
        CheckConstraint("start_ts < end_ts", name="ck_price_coverage_range"),
    )

    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    kind: Mapped[str] = mapped_column(String(4), primary_key=True)
    start_ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    end_ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))


BACKFILL_STATUSES = ("pending", "done", "error")


class PriceBackfill(Base):
    """The backfill of one symbol and kind, from the most recent backwards: `cursor_ts` is the oldest instant already
    filled (None: not started), `target_ts` where it stops. `done` = reached the target or the provider's history
    ended (`note`). `refreshed_on`: the evening refresh of the daily bars (1d only). `probe_on`: the day from which a
    daily row done short of its target is asked again for older bars (`storico.backfill`; None: not to be asked)."""

    __tablename__ = "price_backfill"
    __table_args__ = (
        CheckConstraint("kind in ('1m', '1d')", name="ck_price_backfill_kind"),
        CheckConstraint("status in ('pending', 'done', 'error')", name="ck_price_backfill_status"),
    )

    symbol: Mapped[str] = mapped_column(String(32), primary_key=True)
    kind: Mapped[str] = mapped_column(String(4), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), default="pending", server_default=text("'pending'"))
    target_ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    cursor_ts: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    provider: Mapped[str | None] = mapped_column(String(32))
    calls: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    bars: Mapped[int] = mapped_column(BigInteger, default=0, server_default=text("0"))
    empty_chunks: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    note: Mapped[str | None] = mapped_column(String(300))
    refreshed_on: Mapped[date | None] = mapped_column(Date)
    probe_on: Mapped[date | None] = mapped_column(Date)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


SEND_STATUSES = ("confirmed", "rejected", "failed", "stale")


class StoricoSend(Base):
    """The last send of one «storico» file (kind, UTC day) to Sestante: `confirmed` (200/201), `rejected` (400 or
    too big: waits for a fix), `failed` (retried next pass), `stale` (confirmed, then the backfill added data to the
    day: sent again with the next version)."""

    __tablename__ = "storico_sends"
    __table_args__ = (
        CheckConstraint("tipo in ('1d', '1m', 'prezzi', 'notizie', 'macro', 'sentimento', 'previsioni', 'eventi')",
                        name="ck_storico_sends_tipo"),
        CheckConstraint("status in ('confirmed', 'rejected', 'failed', 'stale')", name="ck_storico_sends_status"),
        Index("ix_storico_sends_sent_at", "sent_at"),
    )

    tipo: Mapped[str] = mapped_column(String(16), primary_key=True)
    giorno: Mapped[date] = mapped_column(Date, primary_key=True)
    version: Mapped[int] = mapped_column(Integer, default=1, server_default=text("1"))
    status: Mapped[str] = mapped_column(String(16))
    rows: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    http_status: Mapped[int | None] = mapped_column(Integer)
    message: Mapped[str | None] = mapped_column(String(500))
    attempts: Mapped[int] = mapped_column(Integer, default=1, server_default=text("1"))
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
