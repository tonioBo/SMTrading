"""The settings of uso n. 8 in `app_settings` (all off after deploy).

- the job's switch is `conference_call` among the GPU page's switches (`newsllm.settings.SWITCH_NAMES`, off), its
  model the lavoro `conference_call` (`newsllm.settings.JOBS`, UNSET_BY_DEFAULT: none until the owner chooses);
- FONTI_KEY {sec_edgar, richieste_agenti}: the automatic SEC EDGAR source and the agents' requests
  (request_call_summary), both off (a missing key is off);
- ASR_KEY {base_url, model, timeout_s}: the speech-to-text server (`asr.AsrConfig`; no base_url: not configured);
- STATE_KEY: what the job last did (`job.py`)."""

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.conferencecall.asr import AsrConfig
from smtrading.newsllm.settings import _get, _put

SWITCH = "conference_call"
LAVORO = "conference_call"
FONTI_KEY = "conferencecall.fonti"
FONTI = ("sec_edgar", "richieste_agenti")
ASR_KEY = "conferencecall.asr"
ASR_FIELDS = ("base_url", "model", "timeout_s")
STATE_KEY = "conferencecall.state"


async def _dict(session: AsyncSession, key: str) -> dict[str, Any]:
    v = await _get(session, key)
    return dict(v) if isinstance(v, dict) else {}


async def load_fonti(session: AsyncSession) -> dict[str, bool]:
    stored = await _dict(session, FONTI_KEY)
    return {f: stored.get(f) is True for f in FONTI}


async def save_fonti(session: AsyncSession, changes: dict[str, bool]) -> dict[str, bool]:
    unknown = set(changes) - set(FONTI)
    if unknown:
        raise ValueError(f"fonte sconosciuta: {', '.join(sorted(unknown))}")
    await _put(session, FONTI_KEY, {**await load_fonti(session), **{k: bool(v) for k, v in changes.items()}})
    await session.flush()
    return await load_fonti(session)


async def load_asr_raw(session: AsyncSession) -> dict[str, Any]:
    stored = await _dict(session, ASR_KEY)
    return {k: stored.get(k) for k in ASR_FIELDS}


async def load_asr(session: AsyncSession) -> AsrConfig:
    return AsrConfig.of(await load_asr_raw(session))


async def save_asr(session: AsyncSession, changes: dict[str, Any]) -> AsrConfig:
    """Stores the given fields (None or "": back to the default; base_url must be http(s))."""
    unknown = set(changes) - set(ASR_FIELDS)
    if unknown:
        raise ValueError(f"campo sconosciuto: {', '.join(sorted(unknown))}")
    url = changes.get("base_url")
    if url and not str(url).strip().lower().startswith(("http://", "https://")):
        raise ValueError("base_url deve iniziare con http:// o https://")
    stored = await load_asr_raw(session)
    for k, v in changes.items():
        stored[k] = None if v is None or (isinstance(v, str) and not v.strip()) else (
            v.strip() if isinstance(v, str) else v)
    await _put(session, ASR_KEY, {k: v for k, v in stored.items() if v is not None})
    await session.flush()
    return await load_asr(session)


async def load_state(session: AsyncSession) -> dict[str, Any]:
    return await _dict(session, STATE_KEY)


async def save_state(session: AsyncSession, state: dict[str, Any]) -> None:
    await _put(session, STATE_KEY, state)
