"""The register of the controlled runs: one row per scheduled fire of a controlled routine
(`giri.routines`), with what SMTrading decided and why.

`esito`:
- `partito`: SMTrading asked Paperclip to start the routine (accepted);
- `saltato`: nothing to decide, not started (`motivi`: what was checked and found quiet);
- `paperclip`: the routine's own schedule trigger is still on in Paperclip: it starts it, SMTrading
  does not (no double run while the triggers are being switched off);
- `in_corso`: claimed, the request to Paperclip in flight (a crash leaves it: retried with the same
  idempotency key while the fire is recent);
- `errore`: the request to Paperclip failed (`errore`), retried while the fire is recent;
- `perso`: the worker reached the fire too late (stopped) and it was not the last one missed in
  the recovery window (`giri.job.RECOVER`): neither started nor skipped;
- `fallito`: started, but its Paperclip execution ended cancelled or blocked (the reader's copy):
  not a run that was done: the next control reads from the run before it (revisione 16/12).

`perche`: `primo_del_giorno` (always started), `orario_fisso` (a «parte sempre» time of the switch's
setting, `giri.settings`), `controllo` (the control found something),
`dubbio` (the control failed or lacked data: started anyway), `niente` (skipped)."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, DateTime, Identity, Index, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from smtrading.common.db import Base

PARTITO, SALTATO, PAPERCLIP, IN_CORSO, ERRORE, PERSO, FALLITO = (
    "partito", "saltato", "paperclip", "in_corso", "errore", "perso", "fallito")
STARTED = (PARTITO, PAPERCLIP)  # the agent ran (or Paperclip ran it); not FALLITO
PRIMO, CONTROLLO, DUBBIO, NIENTE, SEMPRE = (
    "primo_del_giorno", "controllo", "dubbio", "niente", "orario_fisso")


class Giro(Base):
    __tablename__ = "giri"
    __table_args__ = (UniqueConstraint("routine_id", "fire_at", name="uq_giri_routine_fire"),
                      Index("ix_giri_fire_at", "fire_at"))

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    routine_id: Mapped[str] = mapped_column(String(64))
    routine: Mapped[str] = mapped_column(String(128))
    agente: Mapped[str] = mapped_column(String(64))  # the agent's name («Risk Manager»)
    agent_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    fire_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    deciso_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    esito: Mapped[str] = mapped_column(String(16))
    perche: Mapped[str | None] = mapped_column(String(32))
    motivi: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    controlli: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    run_id: Mapped[str | None] = mapped_column(String(64))
    errore: Mapped[str | None] = mapped_column(String(300))
    tentativi: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
