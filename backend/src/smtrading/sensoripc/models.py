"""`pc_sensor_snapshots` (migration 0083): one row per reading of the PC's sensors (every minute), thinned by the job
(`job.compatta`: whole for 24 hours, then only `valori` one per 5 minutes, after 7 days one per 15, kept 30 days).

- `ok`: the reader answered; else `errore` says why («non raggiungibile» …) and `sensori`/`valori` are null;
- `sensori`: the shown sensors of the reading (`lettura.Sensore.to_dict`, the hidden fan headers left out); null in
  the readings older than 24 hours;
- `valori`: {sensor id: value} of the key sensors only (`servizio.CHIAVE`), what the 24-hour charts read."""

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Boolean, DateTime, Index, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from smtrading.common.db import Base


class PcSensorSnapshot(Base):
    __tablename__ = "pc_sensor_snapshots"
    __table_args__ = (Index("ix_pc_sensor_snapshots_letto_at", "letto_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    letto_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    ok: Mapped[bool] = mapped_column(Boolean)
    errore: Mapped[str | None] = mapped_column(String(300))
    sensori: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    valori: Mapped[dict[str, float] | None] = mapped_column(JSONB)
