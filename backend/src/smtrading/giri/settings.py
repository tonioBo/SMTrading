"""The switch of the «giri semplici»: `app_settings["giri_controllati"]` = {"on"}, default OFF
(owner 16/12/2026: the main session switches it on when the control goes live, after the
Paperclip schedule triggers of the controlled routines are off).

Off: SMTrading starts nothing and Paperclip's schedule triggers run the agents as before. On:
SMTrading's worker starts the controlled routines at their times, when the control says so."""

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.risk.models import AppSetting

SETTINGS_KEY = "giri_controllati"


def _on(raw: Any) -> bool:
    return bool(raw.get("on", False)) if isinstance(raw, dict) else False


async def giri_on(session: AsyncSession) -> bool:
    return _on(await session.scalar(select(AppSetting.value).where(AppSetting.key == SETTINGS_KEY)))


def giri_dto(raw: Any) -> dict[str, Any]:
    return {"on": _on(raw)}


def clean_giri(body: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    out = dict(current)
    if body.get("on") is not None:
        if not isinstance(body["on"], bool):
            raise SMTError(ErrorCode.INVALID_ORDER, "giri controllati: on deve essere vero o falso",
                           {"field": SETTINGS_KEY})
        out["on"] = body["on"]
    return out
