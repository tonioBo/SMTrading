"""The switches and the state of the local model's work, in `app_settings`.

Switches (owner's request of 08/12: «la possibilità di accendere e spegnere»), all OFF after deploy:
- `modello` — the master: the `local_llm` connector's `enabled` (off: no job does anything, no call to the PC);
- `classificazione` — the 15-minute reading of the new news;
- `sentinella` — the alerts on the real-money holdings;
- `recupero` — the nightly reading of the past news never read;
- `ripasso` — the nightly re-reading of the archive read by an older version (a new prompt or model: spec
  2026-12-10-notizie-ripasso-arricchito), after the new and the arrears; OFF by default;
- `riassunti` — the digests of the news for the agents (uso 4, spec 2026-12-11-riassunti-agenti, `newsllm.riassunti`);
- `podcast` — the daily audio podcast (smtrading.podcast, owner 09/12), ON by default: it runs with the master off
  too (then without the model's narration, templates only); `podcast_ita` / `podcast_usa` each edition (ON too);
  `podcast_voce_b` the voice B (E16, VoxCPM2 through the bus SMMesh only, `podcast.scheda`), OFF: off, Kokoro on
  the CPU as before; on, no Kokoro when the bus fails (the episode has no audio and the failure is signalled).
- `umore` / `umore_avviso` — «umore dei social» (smtrading.umore, spec 2026-12-11): the hourly reading of the
  public posts on our titles, and its Telegram signal on the spikes of the real-money holdings; both OFF.
- `documenti` / `documenti_ue` — uso 6 (spec 2026-12-11-documenti-societari-design): the reading of the companies'
  official documents (SEC EDGAR) and of the European issuers' press releases (`smtrading.documenti`), both OFF.
- `documenti_pdf` — E22 (19/12): with `documenti` and `documenti_ue` on, also the PDFs the press releases link: their
  text, and the pages without text, slides and large figures read by the vision model of the job `visione`, OFF.
- `prima_dei_conti` — the «prima dei conti» cards (smtrading.primadeiconti, use n. 7, 11/12), OFF;
  `prima_dei_conti_telegram` their Telegram message to Matteo, OFF.
- `conference_call` — the results calls transcribed and summarised (smtrading.conferencecall, uso n. 8), OFF.
- `banche_centrali`, `dati_macro`, `internal_dealing`, `legami`, `voci` — the five pieces of information for the
  agents of 15-16/12 (smtrading.informazioni), all OFF; `internal_dealing` reads the SEC Form 4 by code: it needs
  neither the model nor the master.
- `notizie_sera` — E10 (owner 13/12): the evening silent message of the grave news on titles not ours
  (`newsllm.serale`), ON by default; it reads the database only, so it works with the master off too.
- `protezione_testi` — the protection of the agents from instructions hidden in the texts (smtrading.protezione,
  owner 18/12), ON by default; patterns only, it needs neither the model nor the master.
- `traduzione_notizie` — the headlines in Italian on the page «Notizie» (newsllm.traduzioni, owner 18/12), OFF.
- `resoconto_mensile` — the monthly PDF report (smtrading.resoconto, idea 21, 19/12), OFF; it needs neither the model
  nor the master: without them its comment is made of fixed sentences.
The others live in SWITCHES_KEY; a missing key is off, `podcast`'s on (SWITCH_DEFAULTS).

State (STATE_KEY, written by `newsllm.job`, read by the portal, the system sentinel and «Lavori notturni»): plain
JSON, see `job.py`.

Models (MODELS_KEY, owner's request of 10/12 for the 16 GB card): the model of each job (JOBS: the news
classification, the podcast's narration and the new uses of the 16 GB card of 11/12), one of `client.MODELS` (the
names llama-swap serves); a job without a stored choice (or with a name no longer in the whitelist) uses the
connector's `model` (default `client.MODEL`, the 4B) — except the jobs of UNSET_JOBS (the new uses, the owner's «?»):
without a choice their model is None and the job does nothing (the owner picks it after the model test bench; never
another job's model).
`prepare(session, job)` is the connector prepared for that job's requests (its model, and its name as `lavoro`: its
place in the GPU's queue, `newsllm.regista`).

Version: PROMPT_VERSION + the classification's model; the lab sees only the current one (a new model is a new
version: the archive is read again at night)."""

import dataclasses
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from smtrading.connectors.models import Connector
from smtrading.connectors.service import get_connector_config, update_connector
from smtrading.datasources import gateway
from smtrading.newsllm import client
from smtrading.newsllm.prompt import PROMPT_VERSION
from smtrading.risk.models import AppSetting

CONNECTOR = "local_llm"
SWITCHES_KEY = "newsllm.switches"
STATE_KEY = "newsllm.state"
# the five pieces of information of 15-16/12 (smtrading.informazioni, usi 5-9 of the week), each OFF by default
INFORMAZIONI = ("banche_centrali", "dati_macro", "internal_dealing", "legami", "voci")
SWITCH_NAMES = ("classificazione", "sentinella", "recupero", "podcast", "podcast_ita", "podcast_usa", "ripasso",
                "umore", "umore_avviso", "riassunti", "documenti", "documenti_ue", "documenti_pdf", "prima_dei_conti",
                "prima_dei_conti_telegram", "conference_call", "notizie_sera", "podcast_voce_b", "protezione_testi",
                "traduzione_notizie", "resoconto_mensile",
                *INFORMAZIONI)
SWITCH_DEFAULTS = {"podcast": True, "podcast_ita": True, "podcast_usa": True, "notizie_sera": True,
                   "protezione_testi": True}
MASTER = "modello"
MODELS_KEY = "newsllm.modelli"
# the jobs of the five pieces of information that ask the model (internal dealing is read by code: no model)
INFORMAZIONI_JOBS = ("banche_centrali", "dati_macro", "legami", "voci")
JOBS = ("classificazione", "podcast", "fonti_eu", "umore", "riassunti", "documenti", "prima_dei_conti", "conference_call",
        *INFORMAZIONI_JOBS, "traduzione_notizie", "resoconto_mensile", "visione")
# the new uses of 11/12 and 16/12: no model until the owner chooses one (None, never the connector's or another job's
# model)
UNSET_JOBS = frozenset({"fonti_eu", "umore", "riassunti", "documenti", "prima_dei_conti", "conference_call",
                        *INFORMAZIONI_JOBS, "traduzione_notizie", "resoconto_mensile", "visione"})
# the jobs that look at pictures: their whitelist is `client.VISIONE`, never `client.MODELS` (nor the other way round)
VISION_JOBS = frozenset({"visione"})
NO_MODEL = "no_model"  # `prepare`'s SMTError reason for a job of UNSET_JOBS without a model


def modelli_per(job: str) -> dict[str, str]:
    """The models `job` may use: {name: label}."""
    return client.VISIONE if job in VISION_JOBS else client.MODELS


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


async def load_models(session: AsyncSession) -> dict[str, str | None]:
    """{job: model} for every job in JOBS (None: a job of UNSET_JOBS without a choice)."""
    stored = await _get(session, MODELS_KEY)
    stored = stored if isinstance(stored, dict) else {}
    default = (await model_config(session))[1]
    return {j: stored[j] if stored.get(j) in modelli_per(j) else (None if j in UNSET_JOBS else default)
            for j in JOBS}


async def save_models(session: AsyncSession, changes: dict[str, str | None]) -> dict[str, str | None]:
    """Stores the model of the jobs in `changes` (None: back to the connector's model, or no model for a job of
    UNSET_JOBS); ValueError on an unknown job
    or a model not in the whitelist. Returns every job's model."""
    for job, model in changes.items():
        if job not in JOBS:
            raise ValueError(f"lavoro sconosciuto: {job}")
        if model is not None and model not in modelli_per(job):
            raise ValueError(f"modello non previsto: {model}")
    stored = await _get(session, MODELS_KEY)
    stored = dict(stored) if isinstance(stored, dict) else {}
    for job, model in changes.items():
        if model is None:
            stored.pop(job, None)
        else:
            stored[job] = model
    await _put(session, MODELS_KEY, stored)
    await session.flush()
    return await load_models(session)


async def job_model(session: AsyncSession, job: str) -> str | None:
    """The model of a job; None for a job of UNSET_JOBS without a choice (it does nothing)."""
    return (await load_models(session))[job]


async def _model_of(session: AsyncSession, job: str) -> str:
    model = await job_model(session, job)
    assert model is not None, f"{job}: the model is always set for jobs outside UNSET_JOBS"
    return model


async def prepare(session: AsyncSession, job: str) -> gateway.Prepared:
    """The connector ready for `job`'s requests (its config with the job's model); SMTError when it is off, or when
    the job (one of UNSET_JOBS) has no model chosen (reason NO_MODEL; the jobs check `job_model` first)."""
    prep = await gateway.prepare_source(session, CONNECTOR)
    model = await job_model(session, job)
    if model is None:
        raise gateway.unavailable(CONNECTOR, f"nessun modello scelto per il lavoro «{job}»", NO_MODEL)
    return dataclasses.replace(prep, config={**(prep.config or {}), "model": model, "lavoro": job})


def version_of(model: str) -> str:
    return f"{PROMPT_VERSION}|{model}"


async def current_version(session: AsyncSession) -> str:
    return version_of(await _model_of(session, "classificazione"))


async def load_state(session: AsyncSession) -> dict[str, Any]:
    raw = await _get(session, STATE_KEY)
    return dict(raw) if isinstance(raw, dict) else {}


async def save_state(session: AsyncSession, state: dict[str, Any]) -> None:
    await _put(session, STATE_KEY, state)
