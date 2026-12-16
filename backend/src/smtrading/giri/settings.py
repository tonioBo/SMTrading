"""The switch of the «giri semplici»: `app_settings["giri_controllati"]` = {"on"}, default OFF
(owner 16/12/2026: the main session switches it on when the control goes live, after the
Paperclip schedule triggers of the controlled routines are off).

Off: SMTrading starts nothing and Paperclip's schedule triggers run the agents as before. On:
SMTrading's worker starts the controlled routines at their times, when the control says so."""

import re
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.risk.models import AppSetting

SETTINGS_KEY = "giri_controllati"
# the «parte sempre» times (Rome HH:MM) per agent role: started without the control, like the first
# of the day (Matteo 16/12: the PM's 15:35 «Ciclo apertura USA» and 22:15 «Chiusura USA» too).
# Stored as `sempre` in the switch's value; absent → this default.
DEFAULT_SEMPRE: dict[str, list[str]] = {
    "risk_manager": ["09:00"], "portfolio_manager": ["09:05", "15:35", "22:15"]}
_HHMM = re.compile(r"^([01][0-9]|2[0-3]):[0-5][0-9]$")


def _on(raw: Any) -> bool:
    return bool(raw.get("on", False)) if isinstance(raw, dict) else False


async def giri_on(session: AsyncSession) -> bool:
    return _on(await session.scalar(select(AppSetting.value).where(AppSetting.key == SETTINGS_KEY)))


def giri_since_of(raw: Any) -> datetime | None:
    """When the switch went on (None: off, or on with no time recorded: no boundary). The fires
    before it were Paperclip's own (go-live: its triggers were still on): neither started nor
    judged here."""
    if not _on(raw):
        return None
    try:
        return datetime.fromisoformat(raw["since"])
    except (KeyError, TypeError, ValueError):
        return None


async def giri_since(session: AsyncSession) -> datetime | None:
    return giri_since_of(await session.scalar(select(AppSetting.value).where(AppSetting.key == SETTINGS_KEY)))


def sempre_of(raw: Any) -> dict[str, list[str]]:
    """The «parte sempre» times per role (the default when not stored or not readable)."""
    v = raw.get("sempre") if isinstance(raw, dict) else None
    if not isinstance(v, dict):
        return {k: list(x) for k, x in DEFAULT_SEMPRE.items()}
    return {role: [t for t in v.get(role, []) if isinstance(t, str) and _HHMM.match(t)]
            for role in DEFAULT_SEMPRE}


async def giri_sempre(session: AsyncSession) -> dict[str, list[str]]:
    return sempre_of(await session.scalar(select(AppSetting.value).where(AppSetting.key == SETTINGS_KEY)))


def giri_dto(raw: Any) -> dict[str, Any]:
    return {"on": _on(raw)}


def giri_controllati_dto(raw: Any) -> dict[str, Any]:
    return {"on": _on(raw), "sempre": sempre_of(raw)}


def _clean_sempre(v: Any) -> dict[str, list[str]]:
    def bad(msg: str) -> SMTError:
        return SMTError(ErrorCode.INVALID_ORDER, f"giri controllati, orari «parte sempre»: {msg}",
                        {"field": SETTINGS_KEY})

    if not isinstance(v, dict):
        raise bad("un elenco di orari per agente")
    out = {}
    for role, times in v.items():
        if role not in DEFAULT_SEMPRE:
            raise bad(f"agente sconosciuto «{role}» (risk_manager, portfolio_manager)")
        if not isinstance(times, list) or not all(isinstance(t, str) and _HHMM.match(t) for t in times):
            raise bad(f"orari di {role} nella forma HH:MM")
        out[role] = sorted(set(times))
    return out


def clean_giri(body: dict[str, Any], current: dict[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
    """The stored value: `on`, and `since` (when it went on, see giri_since_of)."""
    out = dict(current)
    if body.get("on") is not None:
        if not isinstance(body["on"], bool):
            raise SMTError(ErrorCode.INVALID_ORDER, "giri controllati: on deve essere vero o falso",
                           {"field": SETTINGS_KEY})
        if body["on"] and not _on(current):
            out["since"] = (now or datetime.now(UTC)).isoformat()
        elif not body["on"]:
            out.pop("since", None)
        out["on"] = body["on"]
    if body.get("sempre") is not None:
        out["sempre"] = {**sempre_of(current), **_clean_sempre(body["sempre"])}
    return out
