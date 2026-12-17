"""The GPU's bus (SMMesh) with the real database (migrated, its key encrypted with the master key): the connector row
born OFF by migration 0090, the local model's config without the bus until it is on AND has the key, the key never in
the «Connettori» API, the connector's test and the health written when the node refuses the key. FAKE node (httpx
MockTransport), never the real one."""

import httpx
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading import smmesh
from smtrading.common.config import get_settings
from smtrading.common.db import make_engine
from smtrading.common.errors import SMTError
from smtrading.connectors.models import Connector
from smtrading.connectors.service import update_connector
from smtrading.datasources import gateway
from smtrading.newsllm import settings as llm

KEY = "smk-integrazione-55667788"


@pytest.fixture(autouse=True)
def master_key(monkeypatch):
    for k, v in {"SMT_MASTER_KEY": "test-master-key", "SMT_ADMIN_EMAIL": "a@example.com",
                 "SMT_ADMIN_PASSWORD": "pw", "SMT_DATABASE_URL": "postgresql+asyncpg://x/y",
                 "SMT_REDIS_URL": "redis://x"}.items():
        monkeypatch.setenv(k, v)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


async def test_born_off_and_the_local_model_unchanged(db_session):
    row = await db_session.get(Connector, "smmesh")
    assert row is not None and row.enabled is False
    await llm.save_switches(db_session, {"modello": True})
    prep = await llm.prepare(db_session, "classificazione")
    assert "smmesh" not in prep.config
    assert await smmesh.load(db_session) is None
    # on without the key (M1, 17/12): the bus broken, never llama-swap
    await update_connector(db_session, "smmesh", enabled=True)
    prep = await llm.prepare(db_session, "classificazione")
    assert prep.config["smmesh"] == {"errore": smmesh.CONFIG_SENZA_CHIAVE}


async def test_on_with_the_key_every_job_goes_to_the_node(db_session):
    await llm.save_switches(db_session, {"modello": True})
    await update_connector(db_session, "smmesh", enabled=True, config={"project_key": KEY})
    prep = await llm.prepare(db_session, "classificazione")
    assert prep.config["smmesh"] == {"url": "http://host.docker.internal:8471", "key": KEY, "node": "DESKTOP-175KBOO"}
    assert prep.config["lavoro"] == "classificazione"
    from smtrading.common import logsetup

    assert KEY in logsetup._registered  # masked in the logs
    # the local model's own stored config is untouched (nothing of the bus is written in its row)
    from smtrading.connectors.service import get_connector_config

    assert "smmesh" not in await get_connector_config(db_session, "local_llm")
    await update_connector(db_session, "smmesh", config={"project_key": KEY, "base_url": "http://altro:8471/",
                                                         "node_name": "PC-2"})
    mesh = await smmesh.load(db_session)
    assert (mesh.url, mesh.node) == ("http://altro:8471", "PC-2")
    # switched off again: as before
    await update_connector(db_session, "smmesh", enabled=False)
    assert "smmesh" not in (await llm.prepare(db_session, "classificazione")).config


async def test_wrong_key_is_written_on_the_bus_connector(fresh_db, redis_url, monkeypatch):
    """The local model's request refused by the node (401): the round fails without llama-swap, the `smmesh`
    connector's health is «error» with the reason (the «Connettori» page, «Salute del sistema»), never the key."""
    from redis.asyncio import Redis

    from smtrading.admin.system_health import WARN, _smmesh

    engine = make_engine(fresh_db)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    redis = Redis.from_url(redis_url)
    calls = []

    def node(r: httpx.Request) -> httpx.Response:
        calls.append(str(r.url))
        return httpx.Response(401, json={"error": {"code": "unauthorized", "message": "bad key"}})

    monkeypatch.setattr(gateway, "client_factory", lambda: httpx.AsyncClient(transport=httpx.MockTransport(node)))
    try:
        async with sm() as s:
            await llm.save_switches(s, {"modello": True})
            await update_connector(s, "smmesh", enabled=True, config={"project_key": KEY})
            await s.commit()
        async with sm() as s:
            prep = await llm.prepare(s, "classificazione")
        with pytest.raises(SMTError) as e:  # the gateway's LlmUnavailable
            async with gateway.use_source(prep, sm, redis) as src:
                await src.chat({"model": "qwen3-4b-instruct-2507", "messages": []})
        assert KEY not in str(e.value.message)
        assert calls and all(c.startswith("http://host.docker.internal:8471/") for c in calls)
        async with sm() as s:
            bus = await s.get(Connector, "smmesh")
            assert bus.health_status == "error" and "HTTP 401" in bus.last_error and KEY not in bus.last_error
            health = await _smmesh(s)
        assert health["status"] == WARN and "HTTP 401" in health["summary"]
    finally:
        await redis.aclose()
        await engine.dispose()


@pytest.mark.parametrize("down", ["refused", "no_node_available", "model_downloading"])
async def test_node_unreachable_never_falls_back_and_marks_the_bus_attention(fresh_db, redis_url, monkeypatch, down):
    """Bus on, the node not taking connections or answering 503 no_node_available (16/12 23:05): never llama-swap nor
    the regista; the round gives up as with the regista's bench (GpuOccupata through the gateway), the local model's
    health is left alone, the `smmesh` connector's health says why: «Salute del sistema» shows the bus as
    «attenzione», never «problema»; the node back clears it at its first answer."""
    import contextlib

    from redis.asyncio import Redis

    from smtrading.admin.system_health import OK, WARN, _smmesh
    from smtrading.newsllm import regista

    @contextlib.asynccontextmanager
    async def no_turn(*a, **kw):
        raise AssertionError("never the regista with the bus on")
        yield

    monkeypatch.setattr(regista, "turno", no_turn)
    engine = make_engine(fresh_db)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    redis = Redis.from_url(redis_url)
    node_up = False
    calls = []
    answer = {"choices": [{"message": {"content": "ciao"}}]}

    def handler(r: httpx.Request) -> httpx.Response:
        calls.append(str(r.url))
        if not str(r.url).startswith("http://host.docker.internal:8471/"):
            raise AssertionError("never llama-swap with the bus on")
        if not node_up:
            if down == "refused":
                raise httpx.ConnectError("refused")
            if down == "model_downloading":
                return httpx.Response(503, headers={"Retry-After": "120"},
                                      json={"error": {"code": "model_downloading", "message": "downloading"}})
            return httpx.Response(503, json={"error": {"code": "no_node_available", "message": "paused"}})
        return httpx.Response(200, json=answer)

    monkeypatch.setattr(gateway, "client_factory", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    try:
        async with sm() as s:
            await llm.save_switches(s, {"modello": True})
            await update_connector(s, "smmesh", enabled=True, config={"project_key": KEY})
            await s.commit()
        async with sm() as s:
            prep = await llm.prepare(s, "classificazione")
            before = (await s.get(Connector, "local_llm")).health_status
        with pytest.raises(SMTError) as e:  # the gateway's GpuOccupata: the round stays due
            async with gateway.use_source(prep, sm, redis) as src:
                await src.chat({"model": "qwen3-4b-instruct-2507", "messages": []})
        assert KEY not in str(e.value.message)
        assert len(calls) == 1 and calls[0] == "http://host.docker.internal:8471/v1/chat/completions"
        async with sm() as s:
            bus = await s.get(Connector, "smmesh")
            assert bus.health_status == "error" and KEY not in (bus.last_error or "")
            assert (await s.get(Connector, "local_llm")).health_status == before  # left alone
            health = await _smmesh(s)
        assert health["status"] == WARN
        assert health["summary"] == {
            "refused": "nodo SMMesh non raggiungibile: richieste in attesa",
            "no_node_available": "SMMesh: nessun nodo disponibile per qwen3-4b-instruct-2507",
            "model_downloading": "SMMesh sta scaricando qwen3-4b-instruct-2507"}[down]

        node_up = True  # the node back: the next request goes through it and the bus is ok again
        async with gateway.use_source(prep, sm, redis) as src:
            text, _ = await src.chat({"model": "qwen3-4b-instruct-2507", "messages": []})
        assert text == "ciao"
        async with sm() as s:
            assert (await _smmesh(s))["status"] == OK
    finally:
        await redis.aclose()
        await engine.dispose()



async def test_on_with_settings_not_decryptable_is_an_error_never_llama_swap(fresh_db, redis_url, monkeypatch):
    """M1 (17/12): the connector on, its settings encrypted with another master key (not decryptable): the local
    model's round fails with nothing sent (never llama-swap, never the node), the bus's health is «error» with the
    reason, «Salute del sistema» «attenzione»; switched off, llama-swap as before."""
    from redis.asyncio import Redis

    from smtrading.admin.system_health import OFF, WARN, _smmesh

    engine = make_engine(fresh_db)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    redis = Redis.from_url(redis_url)
    calls = []

    def handler(r: httpx.Request) -> httpx.Response:
        calls.append(str(r.url))
        return httpx.Response(200, json={"choices": [{"message": {"content": "ciao"}}]})

    monkeypatch.setattr(gateway, "client_factory", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    try:
        async with sm() as s:
            await llm.save_switches(s, {"modello": True})
            await update_connector(s, "smmesh", enabled=True, config={"project_key": KEY})
            await s.commit()
        monkeypatch.setenv("SMT_MASTER_KEY", "un-altra-master-key")  # the stored settings no longer decrypt
        get_settings.cache_clear()
        async with sm() as s:
            prep = await llm.prepare(s, "classificazione")
        assert prep.config["smmesh"] == {"errore": smmesh.CONFIG_ILLEGGIBILE}
        with pytest.raises(SMTError) as e:
            async with gateway.use_source(prep, sm, redis) as src:
                await src.chat({"model": "qwen3-4b-instruct-2507", "messages": []})
        assert smmesh.CONFIG_ILLEGGIBILE in str(e.value.message)
        assert calls == []  # neither llama-swap nor the node
        async with sm() as s:
            bus = await s.get(Connector, "smmesh")
            assert bus.health_status == "error" and bus.last_error == smmesh.CONFIG_ILLEGGIBILE
            health = await _smmesh(s)
        assert health["status"] == WARN and health["summary"] == smmesh.CONFIG_ILLEGGIBILE

        async with sm() as s:  # switched off: llama-swap as before
            await update_connector(s, "smmesh", enabled=False)
            await s.commit()
        async with sm() as s:
            prep = await llm.prepare(s, "classificazione")
            assert (await _smmesh(s))["status"] == OFF
        assert "smmesh" not in prep.config
    finally:
        await redis.aclose()
        await engine.dispose()
