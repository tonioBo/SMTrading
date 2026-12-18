from datetime import date, datetime

from sqlalchemy import CheckConstraint, Date, DateTime, Index, Integer, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from smtrading.common.db import Base

EXPORT_STATUSES = ("confirmed", "rejected", "failed")
_STATUSES = ",".join(f"'{s}'" for s in EXPORT_STATUSES)
# the file types (`export.Kind`; «giri» from 16/12, migration 0091): a test checks the three stay equal
EXPORT_KINDS = ("decisioni", "ordini", "esecuzioni", "giri")
_KINDS = ", ".join(f"'{k}'" for k in EXPORT_KINDS)


class NeurographExport(Base):
    """The last send of one file (type decisioni|ordini|esecuzioni|giri, Rome day, version) to Sestante's ingest API
    (smtrading.neurograph.sender): `confirmed` (201/200, never sent again), `rejected` (400
    or too big: that version is not retried) or `failed` (401, 5xx, timeout: retried the
    next night). Also the «Fiume dei flussi» export events (flow.events)."""

    __tablename__ = "neurograph_exports"
    __table_args__ = (
        CheckConstraint(f"status in ({_STATUSES})", name="ck_neurograph_exports_status"),
        CheckConstraint(f"kind in ({_KINDS})",
                        name="ck_neurograph_exports_kind"),
        Index("ix_neurograph_exports_sent_at", "sent_at"),
    )

    kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    status: Mapped[str] = mapped_column(String(16))
    rows: Mapped[int] = mapped_column(Integer)
    http_status: Mapped[int | None] = mapped_column(Integer)
    message: Mapped[str | None] = mapped_column(String(500))
    attempts: Mapped[int] = mapped_column(Integer, default=1, server_default=text("1"))
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


NIGHT_OUTCOMES = ("ok", "outage", "unauthorized")
_OUTCOMES = ",".join(f"'{s}'" for s in NIGHT_OUTCOMES)


class NeurographExportNight(Base):
    """The outcome of one night's run (sender.run_nightly): `outage` (Sestante
    unreachable, 503 or a 5xx on a file), `unauthorized` (key refused) or `ok`; the
    consecutive outage / unauthorized nights decide the «once per streak» alerts."""

    __tablename__ = "neurograph_export_nights"
    __table_args__ = (
        CheckConstraint(f"outcome in ({_OUTCOMES})", name="ck_neurograph_export_nights_outcome"),
    )

    night: Mapped[date] = mapped_column(Date, primary_key=True)
    outcome: Mapped[str] = mapped_column(String(16))
    ran_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
