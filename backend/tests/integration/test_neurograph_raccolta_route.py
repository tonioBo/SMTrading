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
