"""«Storico dei dati» (owner decision of 04/12/2026, addendum to spec 2026-12-02-smtrading-storico-prezzi-design.md):
besides the prices, SMTrading keeps what it reads from the news and the free data sources, from now on.

- `news_items`: every news item read (headline, site, published time, link, symbols, language, tone when the source
  gives one). Never the article body (copyright). One row per story: unique by the normalised link (`link_key`) and
  by the normalised headline of the same UTC day (`title_key`); a story seen again adds its new symbols.
- `macro_observations`: the series of `get_macro` (FRED, ECB, Eurostat), one row per series and observation date
  (a revised value overwrites, `updated_at` moves only then).
- `sentiment_points`: the daily sentiment series (crypto Fear & Greed, the VIX close, the CFTC positions), one row
  per series and day.
- `prediction_quotes`: the prediction-market quotes read (Polymarket; Kalshi stays off), one row per market and UTC
  hour (the last quote of the hour).
- `calendar_events`: macro events (ForexFactory), SEC filings and earnings dates; forecast, previous and actual kept
  and updated when they change.
- `macro_backfill`: the one-off backfill of the macro series' past (per source and series or group).

The full-text index on the headline (`ix_news_items_title_fts`) is created by the migration only
(`storico.models.MIGRATION_ONLY_INDEXES`). Kept forever (metadata only: see the size estimate in the spec addendum)."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from smtrading.common.db import Base


class NewsRow(Base):
    __tablename__ = "news_items"
    __table_args__ = (
        UniqueConstraint("link_key", name="uq_news_items_link_key"),
        UniqueConstraint("title_key", name="uq_news_items_title_key"),
        Index("ix_news_items_published_at", "published_at"),
        Index("ix_news_items_first_seen_at", "first_seen_at"),
        Index("ix_news_items_symbols", "symbols", postgresql_using="gin"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    link_key: Mapped[str] = mapped_column(String(64))
    title_key: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(1000))
    link: Mapped[str | None] = mapped_column(String(2000))
    source: Mapped[str | None] = mapped_column(String(200))
    provider: Mapped[str] = mapped_column(String(32))
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    language: Mapped[str | None] = mapped_column(String(32))
    country: Mapped[str | None] = mapped_column(String(64))
    symbols: Mapped[list[str]] = mapped_column(ARRAY(String(32)), server_default=text("'{}'"))
    tone: Mapped[Decimal | None] = mapped_column(Numeric)


class MacroObservation(Base):
    __tablename__ = "macro_observations"
    __table_args__ = (
        Index("ix_macro_observations_series", "series", "obs_date"),
        Index("ix_macro_observations_updated_at", "updated_at"),
    )

    source: Mapped[str] = mapped_column(String(16), primary_key=True)
    series: Mapped[str] = mapped_column(String(32), primary_key=True)
    obs_date: Mapped[date] = mapped_column(Date, primary_key=True)
    period: Mapped[str] = mapped_column(String(16))
    value: Mapped[Decimal] = mapped_column(Numeric)
    unit: Mapped[str | None] = mapped_column(String(16))
    frequency: Mapped[str | None] = mapped_column(String(16))
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SentimentPoint(Base):
    __tablename__ = "sentiment_points"
    __table_args__ = (Index("ix_sentiment_points_updated_at", "updated_at"),)

    source: Mapped[str] = mapped_column(String(16), primary_key=True)
    series: Mapped[str] = mapped_column(String(48), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    value: Mapped[Decimal] = mapped_column(Numeric)
    label: Mapped[str | None] = mapped_column(String(64))
    data: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PredictionQuote(Base):
    __tablename__ = "prediction_quotes"
    __table_args__ = (
        Index("ix_prediction_quotes_hour", "hour"),
        Index("ix_prediction_quotes_topic_hour", "topic", "hour"),
    )

    source: Mapped[str] = mapped_column(String(16), primary_key=True)
    market_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    hour: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    topic: Mapped[str] = mapped_column(String(16))
    question: Mapped[str] = mapped_column(String(500))
    event: Mapped[str | None] = mapped_column(String(500))
    outcome: Mapped[str | None] = mapped_column(String(100))
    probability_pct: Mapped[Decimal] = mapped_column(Numeric)
    price_basis: Mapped[str | None] = mapped_column(String(8))
    volume_24h: Mapped[int | None] = mapped_column(BigInteger)
    volume_unit: Mapped[str | None] = mapped_column(String(8))
    close_date: Mapped[date | None] = mapped_column(Date)
    url: Mapped[str | None] = mapped_column(String(500))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


EVENT_KINDS = ("macro", "earnings", "filing")


class CalendarEventRow(Base):
    __tablename__ = "calendar_events"
    __table_args__ = (
        UniqueConstraint("event_key", name="uq_calendar_events_event_key"),
        CheckConstraint("kind in ('macro', 'earnings', 'filing')", name="ck_calendar_events_kind"),
        Index("ix_calendar_events_event_date", "event_date"),
        Index("ix_calendar_events_symbol", "symbol", "event_date"),
        Index("ix_calendar_events_updated_at", "updated_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    event_key: Mapped[str] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(32))
    kind: Mapped[str] = mapped_column(String(16))
    symbol: Mapped[str | None] = mapped_column(String(32))
    currency: Mapped[str | None] = mapped_column(String(8))
    title: Mapped[str] = mapped_column(String(500))
    event_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    event_date: Mapped[date] = mapped_column(Date)
    importance: Mapped[str | None] = mapped_column(String(16))
    actual: Mapped[str | None] = mapped_column(String(64))
    forecast: Mapped[str | None] = mapped_column(String(64))
    previous: Mapped[str | None] = mapped_column(String(64))
    form: Mapped[str | None] = mapped_column(String(16))
    link: Mapped[str | None] = mapped_column(String(500))
    data: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class MacroBackfill(Base):
    """The past of one macro series (FRED, Eurostat) or series group (ECB), read once at night: `done`, or `error`
    after MAX_ATTEMPTS (with the `note`)."""

    __tablename__ = "macro_backfill"
    __table_args__ = (
        CheckConstraint("status in ('pending', 'done', 'error')", name="ck_macro_backfill_status"),
    )

    source: Mapped[str] = mapped_column(String(16), primary_key=True)
    item: Mapped[str] = mapped_column(String(48), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), default="pending", server_default=text("'pending'"))
    rows: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    note: Mapped[str | None] = mapped_column(String(300))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
