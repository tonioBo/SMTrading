"""The switches and the state of the local model's work, in `app_settings`.

Switches (owner's request of 08/12: «la possibilità di accendere e spegnere»), all OFF after deploy:
- `modello` — the master: the `local_llm` connector's `enabled` (off: no job does anything, no call to the PC);
- `classificazione` — the 15-minute reading of the new news;
- `sentinella` — the alerts on the real-money holdings;
- `recupero` — the nightly reading of the past news (and of the whole archive after a change of version);
- `podcast` — the daily audio podcast (smtrading.podcast, owner 09/12), ON by default: it runs with the master off
  too (then without the model's narration, templates only); `podcast_ita` / `podcast_usa` each edition (ON too).
The last six live in SWITCHES_KEY; a missing key is off, `podcast`'s on (SWITCH_DEFAULTS).

State (STATE_KEY, written by `newsllm.job`, read by the portal, the system sentinel and «Lavori notturni»): plain
JSON, see `job.py`.

Version: PROMPT_VERSION + the configured model; the lab sees only the current one."""

from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.connectors.models import Connector
from smtrading.connectors.service import get_connector_config, update_connector
from smtrading.newsllm import client
from smtrading.newsllm.prompt import PROMPT_VERSION
from smtrading.risk.models import AppSetting

CONNECTOR = "local_llm"
SWITCHES_KEY = "newsllm.switches"
STATE_KEY = "newsllm.state"
SWITCH_NAMES = ("classificazione", "sentinella", "recupero", "podcast", "podcast_ita", "podcast_usa")
SWITCH_DEFAULTS = {"podcast": True, "podcast_ita": True, "podcast_usa": True}
MASTER = "modello"


async def _get(session: AsyncSession, key: str) -> Any:
    return await session.scalar(select(AppSetting.value).where(AppSetting.key == key))


async def _put(session: AsyncSession, key: str, value: Any) -> None:
    stmt = insert(AppSetting).values(key=key, value=value)
    await session.execute(stmt.on_conflict_do_update(index_elements=["key"], set_={"value": value}))


async def load_switches(session: AsyncSession) -> dict[str, bool]:
    conn = await session.get(Connector, CONNECTOR)
    stored = await _get(session, SWITCHES_KEY)
    stored = stored if isinstance(stored, dict) else {}
    return {MASTER: bool(conn is not None and conn.enabled),
            **{n: _on(stored, n) for n in SWITCH_NAMES}}


def _on(stored: dict[str, Any], name: str) -> bool:
    v = stored.get(name)
    return v if isinstance(v, bool) else SWITCH_DEFAULTS.get(name, False)


async def save_switches(session: AsyncSession, changes: dict[str, bool]) -> dict[str, bool]:
    """Applies `changes` (the master on the connector, the others in SWITCHES_KEY); returns every switch."""
    if MASTER in changes:
        await update_connector(session, CONNECTOR, enabled=bool(changes[MASTER]))
    rest = {k: bool(v) for k, v in changes.items() if k in SWITCH_NAMES}
    if rest:
        stored = await _get(session, SWITCHES_KEY)
        stored = stored if isinstance(stored, dict) else {}
        await _put(session, SWITCHES_KEY, {**{n: _on(stored, n) for n in SWITCH_NAMES}, **rest})
    await session.flush()
    return await load_switches(session)


async def model_config(session: AsyncSession) -> tuple[str, str, float]:
    """(base_url, model, timeout_s) from the connector's config, with the defaults."""
    config = await get_connector_config(session, CONNECTOR) if await session.get(Connector, CONNECTOR) else {}
    src = client.LocalLlm(config, None)  # type: ignore[arg-type]  (no request: reads the config only)
    return src.base_url, src.model, src.timeout_s


def version_of(model: str) -> str:
    return f"{PROMPT_VERSION}|{model}"


async def current_version(session: AsyncSession) -> str:
    return version_of((await model_config(session))[1])


async def load_state(session: AsyncSession) -> dict[str, Any]:
    raw = await _get(session, STATE_KEY)
    return dict(raw) if isinstance(raw, dict) else {}


async def save_state(session: AsyncSession, state: dict[str, Any]) -> None:
    await _put(session, STATE_KEY, state)
