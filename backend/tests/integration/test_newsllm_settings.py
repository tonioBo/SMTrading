"""The switches of «Elaborazioni GPU» (all off after deploy; the master is the connector's `enabled`), the job's state
and the version the lab sees."""

from smtrading.connectors.models import Connector
from smtrading.newsllm import settings
from smtrading.newsllm.prompt import PROMPT_VERSION


async def test_switches_default_off_and_master_is_connector(db_session):
    assert await settings.load_switches(db_session) == {"modello": False, "classificazione": False,
                                                        "sentinella": False, "recupero": False, "podcast": True,
                 "podcast_ita": True, "podcast_usa": True}
    out = await settings.save_switches(db_session, {"modello": True})
    assert out["modello"] is True and (await db_session.get(Connector, "local_llm")).enabled is True
    out = await settings.save_switches(db_session, {"classificazione": True})
    assert out == {"modello": True, "classificazione": True, "sentinella": False, "recupero": False, "podcast": True,
                 "podcast_ita": True, "podcast_usa": True}
    out = await settings.save_switches(db_session, {"modello": False, "recupero": True, "podcast": True,
                 "podcast_ita": True, "podcast_usa": True})
    assert out == {"modello": False, "classificazione": True, "sentinella": False, "recupero": True, "podcast": True,
                 "podcast_ita": True, "podcast_usa": True}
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
