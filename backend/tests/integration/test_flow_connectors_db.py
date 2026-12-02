"""The connectors on the «Fiume dei flussi» (01/12), end to end: the calls recorded per
connector (the market-data router's provider calls, the data-source reads), read back as
river events connector → hub (live, replay, summary), the map's connector nodes (enabled
only) and their health through the admin routes."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from redis.asyncio import Redis
from sqlalchemy import select
from test_admin_users import env  # noqa: F401  (env: the fixture)

from smtrading.common.db import make_engine
from smtrading.common.errors import SMTError
from smtrading.connectors.models import Connector
from smtrading.datasources import gateway
from smtrading.datasources.base import DATA_SOURCES, DataSource
from smtrading.flow import cache as flow_cache
from smtrading.flow.events import collect_events, replay_events
from smtrading.flow.map import flow_map
from smtrading.flow.summary import flow_summary
from smtrading.marketdata import served

T = datetime(2031, 3, 4, 15, 0, tzinfo=UTC)
MS = timedelta(milliseconds=1)


@pytest.fixture(autouse=True)
def _fresh_caches():
    flow_cache.clear_all()
    yield
    flow_cache.clear_all()


@pytest.fixture
async def redis(redis_url):
    r = Redis.from_url(redis_url)
    await r.delete(served.STREAM)
    yield r
    await r.delete(served.STREAM)
    await r.aclose()


# ---- the record ---------------------------------------------------------------------------


async def test_record_and_read_a_window(redis):
    await served.record(redis, "yahoo", "quote", True, now=T)
    await served.record(redis, "fred", served.READ, False, now=T + 5 * MS)
    rows = await served.read(redis, T - MS, T + 5 * MS, 10)
    assert [(r.connector, r.what, r.outcome) for r in rows] == [
        ("yahoo", "quote", "ok"), ("fred", "read", "error")]
    assert rows[0].ts == T and rows[1].ts == T + 5 * MS
    assert await served.read(redis, T, T + 4 * MS, 10) == []  # since excluded
    assert [r.connector for r in await served.read(redis, T - MS, T, 10)] == ["yahoo"]
    assert len(await served.read(redis, T - MS, T + MS * 9, 1)) == 1  # the limit


async def test_old_calls_are_trimmed(redis):
    for i in range(150):  # the trim is approximate: whole stream nodes go
        await served.record(redis, "yahoo", "quote", True, now=T - served.KEEP * 2 + i * MS)
    await served.record(redis, "yahoo", "quote", True, now=T)
    assert await redis.xlen(served.STREAM) < 151


async def test_redis_down_never_blocks():
    class Down:
        async def xadd(self, *a, **kw):
            raise ConnectionError("down")

        async def xrange(self, *a, **kw):
            raise ConnectionError("down")

    await served.record(Down(), "yahoo", "quote", True)
    assert await served.read(Down(), T - MS, T, 10) == []


# ---- who records -------------------------------------------------------------------------


async def calls_of(redis_url):
    r = Redis.from_url(redis_url, decode_responses=True)
    try:
        rows = await r.xrange(served.STREAM)
        return [(f["c"], f["w"], f["o"]) for _, f in rows]
    finally:
        await r.aclose()


class _Probe(DataSource):
    name = "probe_src"
    label = "Probe"
    description = "una fonte di prova"

    async def read(self):
        return (await self._get("https://probe.example.test/x")).text


async def test_a_data_source_read_is_recorded(migrated_db, redis, redis_url, monkeypatch):
    for k, v in (("DATABASE_URL", migrated_db), ("REDIS_URL", redis_url),
                 ("MASTER_KEY", "test-master-key"), ("ADMIN_EMAIL", "admin@example.com"),
                 ("ADMIN_PASSWORD", "test-password")):
        monkeypatch.setenv(f"SMT_{k}", v)
    monkeypatch.setitem(DATA_SOURCES, "probe_src", _Probe)
    answers = iter([httpx.Response(200, text="ok"), httpx.Response(503, text="no")])
    monkeypatch.setattr(gateway, "client_factory", lambda: httpx.AsyncClient(
        transport=httpx.MockTransport(lambda req: next(answers))))
    from sqlalchemy.ext.asyncio import async_sessionmaker
    engine = make_engine(migrated_db)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with sm() as s:
            await s.merge(Connector(name="probe_src", enabled=True))
            await s.commit()
        async with sm() as s:
            async with gateway.open_source(s, sm, redis, "probe_src") as src:
                assert await src.read() == "ok"
            with pytest.raises(SMTError):
                async with gateway.open_source(s, sm, redis, "probe_src") as src:
                    await src.read()
        async with sm() as s:
            await s.delete(await s.get(Connector, "probe_src"))
            await s.commit()
    finally:
        await engine.dispose()
    assert await calls_of(redis_url) == [("probe_src", "read", "ok"),
                                       ("probe_src", "read", "error")]


# ---- the river ---------------------------------------------------------------------------


async def test_calls_become_events_connector_to_hub(db_session, redis):
    await served.record(redis, "yahoo", "quote", True, now=T)
    await served.record(redis, "fred", served.READ, False, now=T + MS)
    events = await collect_events(db_session, since=T - timedelta(seconds=1), until=T + MS,
                                  limit=50, redis=redis)
    conn = [e for e in events if e["kind"] == "conn"]
    assert [(e["path"], e["hops"], e["outcome"], e["who"]) for e in conn] == [
        (["conn:yahoo", "px"], ["prezzi"], "ok", "conn:yahoo"),
        (["conn:fred", "ds"], ["lettura"], "error", "conn:fred")]
    assert all(e["id"].startswith("conn:") for e in conn)
    # without redis (callers that do not pass it): only the database's events
    assert not [e for e in await collect_events(db_session, since=T - timedelta(seconds=1),
                                                until=T + MS, limit=50) if e["kind"] == "conn"]
    page, nxt = await replay_events(db_session, since=T - timedelta(seconds=1), until=T + MS,
                                    limit=1, cursor=None, redis=redis)
    assert [e["id"] for e in page] == [conn[0]["id"]] and nxt is not None
    page, nxt = await replay_events(db_session, since=T - timedelta(seconds=1), until=T + MS,
                                    limit=1, cursor=nxt, redis=redis)
    assert [e["id"] for e in page] == [conn[1]["id"]]


async def test_summary_counts_the_connector_links(db_session, redis):
    now = T + timedelta(seconds=30)
    for i in range(3):
        await served.record(redis, "yahoo", "quote", True, now=T + i * MS)
    out = await flow_summary(db_session, window=1, now=now, tz="Europe/Rome", redis=redis)
    link = out["links"]["conn:yahoo|px"]
    assert link["calls"] == 3 and link["errors"] == 0
    assert link["top_tools"] == [{"tool": "prezzi", "calls": 3}]
    assert out["nodes"]["conn:yahoo"] == 3.0


async def test_map_has_one_node_per_enabled_connector(fresh_db):
    from sqlalchemy.ext.asyncio import AsyncSession
    engine = make_engine(fresh_db)
    try:
        async with AsyncSession(engine) as s:
            await s.merge(Connector(name="alpaca", enabled=True))
            await s.merge(Connector(name="yahoo", enabled=False))
            await s.merge(Connector(name="ecb", enabled=True))
            s.add(Connector(name="ghost_conn", enabled=True))  # no provider: no node
            await s.flush()
            out = await flow_map(s)
            enabled = set((await s.scalars(
                select(Connector.name).where(Connector.enabled.is_(True)))).all())
    finally:
        await engine.dispose()
    nodes = {n["key"]: n for n in out["nodes"]}
    conns = {k: n for k, n in nodes.items() if k.startswith("conn:")}
    assert "conn:alpaca" in conns and "conn:yahoo" not in conns and "conn:ghost_conn" not in conns
    assert {k[5:] for k in conns} == enabled - {"ghost_conn"}
    a = conns["conn:alpaca"]
    assert a["label"] == "Alpaca" and a["hub"] == "px" and a["kind"] == "conn"
    assert a["column"] == nodes["px"]["column"] and a["description"].startswith("Dà ")
    assert conns["conn:ecb"]["hub"] == "ds" and conns["conn:ecb"]["label"] == "BCE"
    for k, n in conns.items():
        assert [k, n["hub"]] in out["links"]
    hubs = [n["hub"] for n in conns.values()]
    assert hubs == sorted(hubs)  # grouped by hub


async def test_routes_carry_the_connectors(env, redis):  # noqa: F811
    email, _ = await env.add_user("admin")
    c = await env.client(email)
    async with env.sm() as s:
        await s.merge(Connector(name="kraken", enabled=True, health_status="error",
                                last_error="HTTP 503"))
        await s.merge(Connector(name="coingecko", enabled=True, health_status="limited",
                                last_error="HTTP 429"))
        await s.commit()
    m = (await c.get("/api/flow/map")).json()
    keys = {n["key"] for n in m["nodes"]}
    assert {"conn:kraken", "conn:coingecko"} <= keys
    h = (await c.get("/api/flow/health")).json()["nodes"]
    assert h["conn:kraken"]["state"] == "errore" and "503" in h["conn:kraken"]["reason"]
    assert h["conn:coingecko"]["state"] == "attenzione"
    now = datetime.now(UTC)
    await served.record(redis, "kraken", "quote", True, now=now - timedelta(seconds=2))
    ev = (await c.get("/api/flow/events")).json()["events"]
    assert any(e["path"] == ["conn:kraken", "px"] for e in ev)
    frm = (now - timedelta(minutes=1)).isoformat()
    to = (now + timedelta(seconds=1)).isoformat()
    rep = (await c.get("/api/flow/events", params={"from": frm, "to": to})).json()["events"]
    assert any(e["path"] == ["conn:kraken", "px"] for e in rep)
    s = (await c.get("/api/flow/summary", params={"window": 1})).json()
    assert s["links"]["conn:kraken|px"]["calls"] >= 1
    t = (await c.get("/api/flow/summary", params={"window": "today"})).json()
    assert t["links"]["conn:kraken|px"]["calls"] >= 1
