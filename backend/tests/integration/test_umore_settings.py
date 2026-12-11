"""«Umore dei social» on the page «Elaborazioni GPU»: the job `umore` has no model until the owner picks one (never
the connector's or another job's), its switches are off after deploy, the page shows why it stands still; the
migration seeds the two social connectors born off."""

# ruff: noqa: F811  (the `env` fixture of test_admin_users, imported then requested)

from test_admin_users import env  # noqa: F401

from smtrading.connectors.models import Connector
from smtrading.newsllm import settings


async def test_umore_born_off_without_model(db_session):
    sw = await settings.load_switches(db_session)
    assert sw["umore"] is False and sw["umore_avviso"] is False
    models = await settings.load_models(db_session)
    assert models["umore"] is None and models["classificazione"] and models["podcast"]
    for name in ("social_bluesky", "social_reddit"):
        conn = await db_session.get(Connector, name)
        assert conn is not None and conn.enabled is False


async def test_umore_model_chosen_then_unset(db_session):
    out = await settings.save_models(db_session, {"umore": "qwen3-14b"})
    assert out["umore"] == "qwen3-14b" and out["classificazione"] == "qwen3-4b-instruct-2507"
    out = await settings.save_models(db_session, {"umore": None})
    assert out["umore"] is None


async def test_gpu_page_shows_umore(env):
    email, _ = await env.add_user("admin")
    c = await env.client(email)
    r = await c.get("/api/elaborazioni-gpu")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["interruttori"]["umore"] is False and body["interruttori"]["umore_avviso"] is False
    assert body["modelli"]["scelti"]["umore"] is None
    assert body["umore"]["fermo"] == "spento"
    r = await c.put("/api/elaborazioni-gpu/modelli", json={"umore": "qwen3-14b"})
    assert r.status_code == 200 and r.json()["modelli"]["scelti"]["umore"] == "qwen3-14b"
    r = await c.put("/api/elaborazioni-gpu/interruttori", json={"umore": True, "umore_avviso": True})
    assert r.status_code == 200, r.text
    assert r.json()["interruttori"]["umore"] is True and r.json()["interruttori"]["umore_avviso"] is True
