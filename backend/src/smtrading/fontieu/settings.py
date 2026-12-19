"""The switches, the company feeds and the state of the European sources, in `app_settings` (the pattern of
`newsllm.settings`: a missing key is off).

    fontieu.interruttori  {"fonti_eu": bool, "fonti": {codice: bool}, "accensioni": {codice: n}}   all off after deploy;
                          n: how many times the source was switched on (itself or with the general switch): a wait
                          (`attese`) born before the last time does not count any more
    fontieu.feed_ir       [{codice, nome, url, lingua, paese, simbolo?, termini}]   the owner's company feeds
    fontieu.stato         {raccolta: {at, fonti: {codice: {voci, nuove, errore}}}, traduzione: {at, tradotte, errori,
                           esito}, ultima_raccolta_at}

The model is the job `fonti_eu` of `newsllm.settings` (an optional job: None until the owner chooses one)."""

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.fontieu import fonti
from smtrading.fontieu.fonti import Fonte
from smtrading.newsllm import settings as llm_settings
from smtrading.newsllm.settings import _get, _put

SWITCHES_KEY = "fontieu.interruttori"
FEED_IR_KEY = "fontieu.feed_ir"
STATE_KEY = "fontieu.stato"
MASTER = "fonti_eu"
JOB = "fonti_eu"


async def load_feed_ir(session: AsyncSession) -> list[Fonte]:
    return fonti.fonti_ir(await _get(session, FEED_IR_KEY))


async def save_feed_ir(session: AsyncSession, raw: list[dict[str, Any]]) -> list[Fonte]:
    """Replaces the company feeds; ValueError (Italian) on an invalid one, a repeated code or too many."""
    if not isinstance(raw, list) or len(raw) > fonti.MAX_IR:
        raise ValueError(f"al più {fonti.MAX_IR} feed delle società")
    parsed = [fonti.fonte_ir(r) for r in raw]
    codes = [f.codice for f in parsed]
    if len(set(codes)) != len(codes):
        raise ValueError("codice del feed ripetuto")
    await _put(session, FEED_IR_KEY, [fonti.ir_dict(f) for f in parsed])
    await session.flush()
    return parsed


async def all_sources(session: AsyncSession) -> list[Fonte]:
    return list(fonti.FONTI_BASE) + await load_feed_ir(session)


async def load_switches(session: AsyncSession) -> dict[str, Any]:
    """{fonti_eu: bool, fonti: {codice: bool}} over every known source (missing = off)."""
    stored = await _get(session, SWITCHES_KEY)
    stored = stored if isinstance(stored, dict) else {}
    per = stored.get("fonti") if isinstance(stored.get("fonti"), dict) else {}
    return {MASTER: stored.get(MASTER) is True,
            "fonti": {f.codice: per.get(f.codice) is True for f in await all_sources(session)}}


async def load_accensioni(session: AsyncSession) -> dict[str, int]:
    stored = await _get(session, SWITCHES_KEY)
    raw = stored.get("accensioni") if isinstance(stored, dict) else None
    return {c: n for c, n in raw.items() if isinstance(n, int)} if isinstance(raw, dict) else {}


async def save_switches(session: AsyncSession, *, master: bool | None = None,
                        per_source: dict[str, bool] | None = None) -> dict[str, Any]:
    """ValueError on an unknown source."""
    cur = await load_switches(session)
    prima = {"fonti": dict(cur["fonti"]), MASTER: cur[MASTER]}
    for code, on in (per_source or {}).items():
        if code not in cur["fonti"]:
            raise ValueError(f"fonte sconosciuta: {code}")
        cur["fonti"][code] = bool(on)
    if master is not None:
        cur[MASTER] = bool(master)
    acc = await load_accensioni(session)
    for code, on in cur["fonti"].items():
        if (on and not prima["fonti"][code]) or (cur[MASTER] and not prima[MASTER]):
            acc[code] = acc.get(code, 0) + 1
    await _put(session, SWITCHES_KEY, {**cur, "accensioni": acc})
    await session.flush()
    return cur


async def active_sources(session: AsyncSession) -> list[Fonte]:
    sw = await load_switches(session)
    return [f for f in await all_sources(session) if sw["fonti"].get(f.codice)]


async def model(session: AsyncSession) -> str | None:
    """The model chosen for the translation, or None (the job does nothing)."""
    return (await llm_settings.load_models(session)).get(JOB)


async def load_state(session: AsyncSession) -> dict[str, Any]:
    raw = await _get(session, STATE_KEY)
    return dict(raw) if isinstance(raw, dict) else {}


async def save_state(session: AsyncSession, state: dict[str, Any]) -> None:
    await _put(session, STATE_KEY, state)
