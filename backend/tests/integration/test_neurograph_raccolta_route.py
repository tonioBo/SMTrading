"""`/api/neurograph-raccolta`: the «Raccolta per il Sestante» setting (stored, mirrored to Redis) and its status."""

# ruff: noqa: F811  (the `admin` fixture of test_admin_markets_explore, imported then requested)

import json

from redis.asyncio import Redis
from test_admin_markets_explore import admin  # noqa: F401

from smtrading.common.config import get_settings
from smtrading.neurograph import raccolta


async def test_get_default_is_off(admin):
    r = await admin.client.get("/api/neurograph-raccolta")
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["on"] is False and "quote" not in b["capacita"] and "quote" in b["capacita_ammesse"]


async def test_put_stores_and_mirrors(admin, redis_url, monkeypatch):
    monkeypatch.setenv("SMT_NEUROGRAPH_EXPORT_KEY", "test-export-key-0123456789")
    get_settings.cache_clear()
    try:
        r = await admin.client.put("/api/neurograph-raccolta",
                                   json={"on": True, "capacita": ["bars", "fonti"],
                                         "fornitori_esclusi": ["Yahoo"]})
        assert r.status_code == 200, r.text
        assert r.json()["capacita"] == ["bars", "fonti"] and r.json()["chiave"] is True
        assert (await admin.client.get("/api/neurograph-raccolta")).json()["fornitori_esclusi"] == ["yahoo"]
        redis = Redis.from_url(redis_url)
        mirror = json.loads(await redis.get(raccolta.MIRROR))
        assert mirror == {"on": True, "capacita": ["bars", "fonti"], "fornitori_esclusi": ["yahoo"]}
        bad = await admin.client.put("/api/neurograph-raccolta", json={"capacita": ["ordini"]})
        assert bad.status_code == 400, bad.text
        st = (await admin.client.get("/api/neurograph-raccolta/stato")).json()
        assert st["righe_in_attesa"] == 0 and st["attiva"] is True and st["ultimo_invio"] is None
        assert st["parti_oggi"] == 0 and st["byte_inviati_oggi"] == 0 and "tetto_giorno" not in st
        await redis.aclose()
    finally:
        get_settings.cache_clear()
        raccolta._reset()


async def test_queue_over_the_cap_moves_to_disk_on_a_real_redis(admin, redis_url, tmp_path, monkeypatch):
    """S2 against a real Redis (MEMORY USAGE, XREVRANGE, XDEL): over the cap the newest records go to disk, none
    lost; the state reaches the portal's status (`coda`) and the Telegram outbox (avviso over the 2 GB threshold,
    here scaled down)."""
    from datetime import UTC, datetime

    from sqlalchemy import select

    from smtrading.neurograph import raccolta_disco
    from smtrading.telegram.models import TelegramOutbox

    d = tmp_path / "coda"
    d.mkdir()
    monkeypatch.setenv("SMT_RACCOLTA_CODA_DIR", str(d))
    monkeypatch.setattr(raccolta_disco, "REDIS_CAP_BYTES", 40_000)
    monkeypatch.setattr(raccolta_disco, "AVVISO_BYTES", 20_000)
    # the free space of the test's disk (a 12 GB tmpfs here) would be under the 20 GB stop of M2
    monkeypatch.setattr(raccolta_disco, "_free_bytes", lambda path: 500 * 1024**3)
    redis = Redis.from_url(redis_url)
    try:
        await redis.delete(raccolta.STREAM, raccolta_disco.STATO_KEY, raccolta_disco.ALERTED_KEY,
                           raccolta_disco.STOP_KEY, raccolta_disco.LOST_KEY)
        ids = [(await redis.xadd(raccolta.STREAM, {"ts": "2026-12-16T10:00:00+00:00", "capacita": "news",
                                                    "fornitore": "finnhub", "classe": "", "chiave": "{}",
                                                    "dati": json.dumps({"i": i, "x": "y" * 500})})).decode()
               for i in range(300)]
        assert await raccolta_disco.redis_bytes(redis) > 40_000
        stato = await raccolta_disco.gestisci_coda(redis, datetime.now(UTC), sessionmaker=admin.sm)
        left = [i.decode() for i, _ in await redis.xrange(raccolta.STREAM)]
        disk = [json.loads(x)["id"] for f in raccolta_disco.disk_parts(d) for x in f.read_text().split("\n")]
        assert left + disk == ids and disk
        assert stato["coda_redis_byte"] <= 40_000 * 1.2  # MEMORY USAGE is sampled: about the cap
        assert stato["avviso"] is True and stato["disco_pezzi"] >= 1
        st = (await admin.client.get("/api/neurograph-raccolta/stato")).json()
        assert st["coda"]["disco_pezzi"] == stato["disco_pezzi"] and st["coda"]["avviso"] is True
        async with admin.sm() as s:
            texts = [o.text for o in await s.scalars(select(TelegramOutbox))]
        assert any(t.startswith("📦 Raccolta per il Sestante") for t in texts)
    finally:
        await redis.delete(raccolta.STREAM, raccolta_disco.STATO_KEY, raccolta_disco.ALERTED_KEY)
        await redis.aclose()


async def test_disk_under_20_gb_loses_the_newest_beyond_the_cap_on_a_real_redis(admin, redis_url, tmp_path,
                                                                                 monkeypatch):
    """M2 (Matteo 16/12) against a real Redis: under 20 GB free nothing goes to disk, the newest records beyond the
    cap are deleted and counted per UTC day, one critical message in the outbox, `persi` in the portal's status."""
    from datetime import UTC, datetime

    from sqlalchemy import select

    from smtrading.neurograph import raccolta_disco
    from smtrading.telegram.models import TelegramOutbox

    d = tmp_path / "coda"
    d.mkdir()
    monkeypatch.setenv("SMT_RACCOLTA_CODA_DIR", str(d))
    monkeypatch.setattr(raccolta_disco, "REDIS_CAP_BYTES", 40_000)
    monkeypatch.setattr(raccolta_disco, "_free_bytes", lambda path: 10 * 1024**3)
    keys = (raccolta.STREAM, raccolta_disco.STATO_KEY, raccolta_disco.ALERTED_KEY, raccolta_disco.STOP_KEY,
            raccolta_disco.LOST_KEY)
    redis = Redis.from_url(redis_url)
    try:
        await redis.delete(*keys)
        ids = [(await redis.xadd(raccolta.STREAM, {"ts": "2026-12-16T10:00:00+00:00", "capacita": "news",
                                                    "fornitore": "finnhub", "classe": "", "chiave": "{}",
                                                    "dati": json.dumps({"i": i, "x": "y" * 500})})).decode()
               for i in range(300)]
        stato = await raccolta_disco.gestisci_coda(redis, datetime.now(UTC), sessionmaker=admin.sm)
        left = [i.decode() for i, _ in await redis.xrange(raccolta.STREAM)]
        assert left == ids[:len(left)] and len(left) < len(ids) and not list(d.iterdir())
        assert sum(stato["persi"].values()) == len(ids) - len(left) == stato["persi_ora"]
        assert stato["disco_fermo"] is True and stato["avviso"] is True
        st = (await admin.client.get("/api/neurograph-raccolta/stato")).json()
        assert st["coda"]["persi"] == stato["persi"]
        async with admin.sm() as s:
            rows = list(await s.scalars(select(TelegramOutbox)))
        assert [o.level for o in rows if o.text.startswith("🚨 Raccolta per il Sestante")] == ["critical"]
    finally:
        await redis.delete(*keys)
        await redis.aclose()
