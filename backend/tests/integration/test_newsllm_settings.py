"""The switches of «Elaborazioni GPU» (all off after deploy; the master is the connector's `enabled`), the job's state
and the version the lab sees."""

from smtrading.common.errors import SMTError
from smtrading.connectors.models import Connector
from smtrading.newsllm import settings
from smtrading.newsllm.prompt import PROMPT_VERSION


async def test_switches_default_off_and_master_is_connector(db_session):
    assert await settings.load_switches(db_session) == {"modello": False, "classificazione": False,
                                                        "sentinella": False, "recupero": False, "podcast": True,
                 "podcast_ita": True, "podcast_usa": True, "ripasso": False, "umore": False, "umore_avviso": False,
                 "riassunti": False, "documenti": False, "documenti_ue": False, "documenti_pdf": False, "prima_dei_conti": False,
                 "prima_dei_conti_telegram": False, "conference_call": False, "notizie_sera": True, "podcast_voce_b": False, "protezione_testi": True, "traduzione_notizie": False, "resoconto_mensile": False,
                 "banche_centrali": False, "dati_macro": False, "internal_dealing": False, "legami": False,
                 "voci": False}
    out = await settings.save_switches(db_session, {"modello": True})
    assert out["modello"] is True and (await db_session.get(Connector, "local_llm")).enabled is True
    out = await settings.save_switches(db_session, {"classificazione": True})
    assert out == {"modello": True, "classificazione": True, "sentinella": False, "recupero": False, "podcast": True,
                 "podcast_ita": True, "podcast_usa": True, "ripasso": False, "umore": False, "umore_avviso": False,
                 "riassunti": False, "documenti": False, "documenti_ue": False, "documenti_pdf": False, "prima_dei_conti": False,
                 "prima_dei_conti_telegram": False, "conference_call": False, "notizie_sera": True, "podcast_voce_b": False, "protezione_testi": True, "traduzione_notizie": False, "resoconto_mensile": False,
                 "banche_centrali": False, "dati_macro": False, "internal_dealing": False, "legami": False,
                 "voci": False}
    out = await settings.save_switches(db_session, {"modello": False, "recupero": True, "podcast": True,
                 "podcast_ita": True, "podcast_usa": True, "umore": False, "umore_avviso": False,
                 "riassunti": False, "prima_dei_conti": False, "prima_dei_conti_telegram": False})
    assert out == {"modello": False, "classificazione": True, "sentinella": False, "recupero": True, "podcast": True,
                 "podcast_ita": True, "podcast_usa": True, "ripasso": False, "umore": False, "umore_avviso": False,
                 "riassunti": False, "documenti": False, "documenti_ue": False, "documenti_pdf": False, "prima_dei_conti": False,
                 "prima_dei_conti_telegram": False, "conference_call": False, "notizie_sera": True, "podcast_voce_b": False, "protezione_testi": True, "traduzione_notizie": False, "resoconto_mensile": False,
                 "banche_centrali": False, "dati_macro": False, "internal_dealing": False, "legami": False,
                 "voci": False}
    out = await settings.save_switches(db_session, {"podcast": False})
    assert out["podcast"] is False and (await settings.load_switches(db_session))["podcast"] is False


async def test_current_version_follows_configured_model(db_session, monkeypatch):
    for k, v in {"SMT_MASTER_KEY": "test-master-key", "SMT_ADMIN_EMAIL": "a@example.com",
                 "SMT_ADMIN_PASSWORD": "pw", "SMT_DATABASE_URL": "postgresql+asyncpg://x/y",
                 "SMT_REDIS_URL": "redis://x"}.items():
        monkeypatch.setenv(k, v)
    assert await settings.current_version(db_session) == f"{PROMPT_VERSION}|qwen3-4b-instruct-2507"
    from smtrading.connectors.service import update_connector
    await update_connector(db_session, "local_llm", config={"model": "altro-modello", "timeout_s": "30"})
    assert await settings.current_version(db_session) == f"{PROMPT_VERSION}|altro-modello"
    base, model, timeout = await settings.model_config(db_session)
    assert (base, model, timeout) == ("http://host.docker.internal:8091", "altro-modello", 30.0)


async def test_state_round_trip(db_session):
    assert await settings.load_state(db_session) == {}
    await settings.save_state(db_session, {"unreachable_since": "2026-12-08T10:00:00+00:00"})
    await settings.save_state(db_session, {"unreachable_since": None, "x": 1})
    assert await settings.load_state(db_session) == {"unreachable_since": None, "x": 1}


async def test_model_per_job_default_4b_whitelisted_and_versions(db_session):
    """«Elaborazioni GPU» picks the model of each job among the whitelist (10/12, the 16 GB card); the classification's
    model makes the version the lab sees; the podcast's does not."""
    import dataclasses

    import pytest

    from smtrading.connectors.service import update_connector

    assert await settings.load_models(db_session) == {"classificazione": "qwen3-4b-instruct-2507",
                                                      "podcast": "qwen3-4b-instruct-2507", "fonti_eu": None,
                                                      "umore": None, "riassunti": None, "documenti": None,
                                                      "prima_dei_conti": None, "conference_call": None, "banche_centrali": None, "dati_macro": None,
                                      "legami": None, "voci": None, "traduzione_notizie": None, "resoconto_mensile": None, "visione": None}
    out = await settings.save_models(db_session, {"podcast": "qwen3-14b"})
    assert out == {"classificazione": "qwen3-4b-instruct-2507", "podcast": "qwen3-14b", "fonti_eu": None,
                   "umore": None, "riassunti": None, "documenti": None, "prima_dei_conti": None,
                   "conference_call": None, "banche_centrali": None, "dati_macro": None,
                                      "legami": None, "voci": None, "traduzione_notizie": None, "resoconto_mensile": None, "visione": None}
    assert await settings.current_version(db_session) == f"{PROMPT_VERSION}|qwen3-4b-instruct-2507"
    await settings.save_models(db_session, {"classificazione": "qwen3.6-35b-a3b"})
    assert await settings.job_model(db_session, "classificazione") == "qwen3.6-35b-a3b"
    assert await settings.current_version(db_session) == f"{PROMPT_VERSION}|qwen3.6-35b-a3b"
    with pytest.raises(ValueError):
        await settings.save_models(db_session, {"podcast": "gpt-qualcosa"})
    with pytest.raises(ValueError):
        await settings.save_models(db_session, {"lavoro-ignoto": "qwen3-14b"})
    # back to the default: the stored choice goes, the connector's own model is used again
    await settings.save_models(db_session, {"classificazione": None})
    await update_connector(db_session, "local_llm", enabled=True)
    assert await settings.job_model(db_session, "classificazione") == "qwen3-4b-instruct-2507"
    # the job's request: the connector's config with the job's model
    prep = await settings.prepare(db_session, "podcast")
    assert prep.config["model"] == "qwen3-14b" and dataclasses.is_dataclass(prep)
    assert prep.config["lavoro"] == "podcast"  # its place in the GPU's queue (newsllm.regista)
    # a name no longer in the whitelist (stored by hand) falls back to the default
    from smtrading.newsllm.settings import MODELS_KEY, _put
    await _put(db_session, MODELS_KEY, {"podcast": "vecchio-modello"})
    assert (await settings.load_models(db_session))["podcast"] == "qwen3-4b-instruct-2507"
    # uso n. 8 (11/12): a job of UNSET_JOBS has no model until chosen, never the connector's or another job's
    await _put(db_session, MODELS_KEY, {"conference_call": "vecchio-modello"})
    assert (await settings.load_models(db_session))["conference_call"] is None
    with pytest.raises(SMTError):  # integrazione/usi-4-9: one error for every UNSET job (reason NO_MODEL)
        await settings.prepare(db_session, "conference_call")
    await settings.save_models(db_session, {"conference_call": "qwen3-14b"})
    assert (await settings.prepare(db_session, "conference_call")).config["model"] == "qwen3-14b"
    await settings.save_models(db_session, {"conference_call": None, "banche_centrali": None, "dati_macro": None,
                                      "legami": None, "voci": None, "traduzione_notizie": None, "resoconto_mensile": None, "visione": None})
    assert await settings.job_model(db_session, "conference_call") is None


async def test_digests_job_has_no_model_until_chosen(db_session):
    """Uso 4 (11/12): the digests' model is unset by default, never the connector's; prepare refuses it; None
    brings it back to unset; a stale name is unset too."""
    import pytest

    from smtrading.common.errors import SMTError
    from smtrading.connectors.service import update_connector
    from smtrading.newsllm.settings import MODELS_KEY, _put

    await update_connector(db_session, "local_llm", enabled=True)
    assert await settings.job_model(db_session, "riassunti") is None
    with pytest.raises(SMTError):
        await settings.prepare(db_session, "riassunti")
    await settings.save_models(db_session, {"riassunti": "gemma-4-12b-it"})
    assert (await settings.prepare(db_session, "riassunti")).config["model"] == "gemma-4-12b-it"
    await settings.save_models(db_session, {"riassunti": None})
    assert await settings.job_model(db_session, "riassunti") is None
    await _put(db_session, MODELS_KEY, {"riassunti": "vecchio-modello"})
    assert await settings.job_model(db_session, "riassunti") is None
    assert (await settings.load_switches(db_session))["riassunti"] is False


async def test_documents_switches_off_and_model_unset_never_another_jobs(db_session, monkeypatch):
    """Uso 6 (spec 2026-12-11-documenti-societari-design): its switches are off and its model is unset by default
    (the owner chooses it after the model tests): never the connector's or another job's model."""
    from smtrading.connectors.service import update_connector

    for k, v in {"SMT_MASTER_KEY": "test-master-key", "SMT_ADMIN_EMAIL": "a@example.com",
                 "SMT_ADMIN_PASSWORD": "pw", "SMT_DATABASE_URL": "postgresql+asyncpg://x/y",
                 "SMT_REDIS_URL": "redis://x"}.items():
        monkeypatch.setenv(k, v)
    sw = await settings.load_switches(db_session)
    assert sw["documenti"] is False and sw["documenti_ue"] is False
    await settings.save_models(db_session, {"classificazione": "qwen3-14b", "podcast": "qwen3-14b"})
    await update_connector(db_session, "local_llm", config={"model": "qwen3-14b"})
    assert await settings.job_model(db_session, "documenti") is None
    out = await settings.save_models(db_session, {"documenti": "gemma-4-12b-it"})
    assert out["documenti"] == "gemma-4-12b-it"
    await update_connector(db_session, "local_llm", enabled=True)
    assert (await settings.prepare(db_session, "documenti")).config["model"] == "gemma-4-12b-it"
    out = await settings.save_models(db_session, {"documenti": None})
    assert out["documenti"] is None
    from smtrading.newsllm.settings import MODELS_KEY, _put
    await _put(db_session, MODELS_KEY, {"documenti": "vecchio-modello"})
    assert await settings.job_model(db_session, "documenti") is None
