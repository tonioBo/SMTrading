"""The connectors on the «Fiume dei flussi» (01/12), end to end: the calls counted per
connector and minute (the market-data router's provider calls, the data-source reads; 02/12:
per-minute totals, `flow.pulses`), read back as river events connector → hub (live, replay,
summary), the map's connector nodes (enabled only) and their health through the admin routes."""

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
from smtrading.flow import pulses
from smtrading.flow.events import collect_events, replay_events
from smtrading.flow.map import flow_map
from smtrading.flow.summary import flow_summary
from smtrading.marketdata import served

T = datetime(2031, 3, 4, 15, 0, tzinfo=UTC)  # a minute's start
MS = timedelta(milliseconds=1)
MIN = timedelta(minutes=1)


@pytest.fixture(autouse=True)
def _fresh_caches():
    flow_cache.clear_all()
    yield
    flow_cache.clear_all()


@pytest.fixture
async def redis(redis_url):
    r = Redis.from_url(redis_url)
    await pulses.clear(r)
    yield r
    await pulses.clear(r)
    await r.aclose()


# ---- the record ---------------------------------------------------------------------------


async def test_record_and_read_a_window(redis):
    await served.record(redis, "yahoo", "quote", True, now=T)
    await served.record(redis, "yahoo", "quote", True, now=T + 30 * 1000 * MS)
    await served.record(redis, "fred", served.READ, False, now=T + 5 * MS)
    await served.record(redis, "yahoo", "quote", True, now=T + MIN)  # the next minute
    rows = await served.read(redis, T - MS, T + MIN, 10)
    assert sorted((r.connector, r.what, r.outcome, r.n) for r in rows) == [
        ("fred", "read", "error", 1), ("yahoo", "quote", "ok", 2)]
    assert all(r.ts == T + MIN for r in rows)  # a minute is read at its end
    assert await served.read(redis, T, T + MIN - MS, 10) == []  # the minute is not over
    assert await served.read(redis, T + MIN, T + 2 * MIN - MS, 10) == []  # since excluded
    assert len(await served.read(redis, T - MS, T + MIN, 1)) == 1  # the limit
    assert [r.n for r in await served.read(redis, T + MIN, T + 2 * MIN, 10)] == [1]


async def test_old_minutes_expire(redis):
    await served.record(redis, "yahoo", "quote", True, now=T)
    ttl = await redis.ttl(pulses.KEY + str(int(T.timestamp()) // 60))
    assert 0 < ttl <= pulses.KEEP_S


async def test_redis_down_never_blocks():
    class Down:
        def pipeline(self, *a, **kw):
            raise ConnectionError("down")

    await served.record(Down(), "yahoo", "quote", True)
    assert await served.read(Down(), T - MS, T + MIN, 10) == []


# ---- who records -------------------------------------------------------------------------


async def calls_of(redis_url):
    r = Redis.from_url(redis_url, decode_responses=True)
    try:
        return await pulses.counted(r, pulses.CONN)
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
    assert await calls_of(redis_url) == [("probe_src", "read", "error", 1),
                                       ("probe_src", "read", "ok", 1)]


# ---- the river ---------------------------------------------------------------------------


async def test_calls_become_events_connector_to_hub(db_session, redis):
    await served.record(redis, "yahoo", "quote", True, now=T)
    await served.record(redis, "yahoo", "quote", True, now=T + 2 * MS)
    await served.record(redis, "fred", served.READ, False, now=T + MS)
    events = await collect_events(db_session, since=T - timedelta(seconds=1), until=T + MIN,
                                  limit=50, redis=redis)
    conn = [e for e in events if e["kind"] == "conn"]
    assert [(e["path"], e["hops"], e["outcome"], e["who"], e["count"]) for e in conn] == [
        (["conn:fred", "ds"], ["lettura"], "error", "conn:fred", 1),
        (["conn:yahoo", "px"], ["prezzi"], "ok", "conn:yahoo", 2)]
    assert all(e["id"].startswith("pulse:") and e["ts"] == T + MIN for e in conn)
    # without redis (callers that do not pass it): only the database's events
    assert not [e for e in await collect_events(db_session, since=T - timedelta(seconds=1),
                                                until=T + MIN, limit=50) if e["kind"] == "conn"]
    page, nxt = await replay_events(db_session, since=T - timedelta(seconds=1), until=T + MIN,
                                    limit=1, cursor=None, redis=redis)
    assert [e["id"] for e in page] == [conn[0]["id"]] and nxt is not None
    page, nxt = await replay_events(db_session, since=T - timedelta(seconds=1), until=T + MIN,
                                    limit=1, cursor=nxt, redis=redis)
    assert [e["id"] for e in page] == [conn[1]["id"]]


async def test_totals_never_crowd_the_database_out(db_session, redis):
    """The audit's first finding: thousands of connector calls kept the agents' calls out of the window."""
    for i in range(40):
        await served.record(redis, f"c{i}", "quote", True, now=T)
    events = await collect_events(db_session, since=T - timedelta(seconds=1), until=T + MIN,
                                  limit=10, redis=redis)
    assert len([e for e in events if e["kind"] == "conn"]) == 10  # their own budget


async def test_summary_counts_the_connector_links(db_session, redis):
    now = T + timedelta(seconds=90)
    for i in range(3):
        await served.record(redis, "yahoo", "quote", True, now=T + i * MS)
    out = await flow_summary(db_session, window=1, now=now, tz="Europe/Rome", redis=redis)
    link = out["links"]["conn:yahoo|px"]
    assert link["calls"] == 3 and link["errors"] == 0
    assert link["top_tools"] == [{"tool": "prezzi", "calls": 3}]
    assert out["nodes"]["conn:yahoo"] == 3.0
    assert out["head"]["truncated"] is False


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
    await served.record(redis, "kraken", "quote", True, now=now - timedelta(seconds=70))
    ev = (await c.get("/api/flow/events")).json()["events"]
    assert any(e["path"] == ["conn:kraken", "px"] and e["count"] == 1 for e in ev)
    frm = (now - timedelta(minutes=3)).isoformat()
    to = (now + timedelta(seconds=1)).isoformat()
    rep = (await c.get("/api/flow/events", params={"from": frm, "to": to})).json()["events"]
    assert any(e["path"] == ["conn:kraken", "px"] for e in rep)
    s = (await c.get("/api/flow/summary", params={"window": 5})).json()
    assert s["links"]["conn:kraken|px"]["calls"] >= 1
    t = (await c.get("/api/flow/summary", params={"window": "today"})).json()
    assert t["links"]["conn:kraken|px"]["calls"] >= 1
