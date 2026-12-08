"""The options switches in the database and the admin API (spec opzioni §1, §8)."""

import uuid

from sqlalchemy import select
from test_admin_config import admin  # noqa: F401  (the fixture)

from smtrading.options import switch


async def _portfolio(client) -> dict:
    r = await client.post("/api/portfolios", json={"name": f"P-{uuid.uuid4().hex[:8]}",
                                                   "initial_cash": "10000"})
    assert r.status_code == 200, r.text
    return r.json()


async def test_seeded_off_and_columns_default_off(admin):  # noqa: F811
    from smtrading.portfolios.models import Portfolio
    from smtrading.risk.models import AppSetting, RiskProfile

    async with admin.sm() as s:
        assert await s.scalar(select(AppSetting.value).where(AppSetting.key == "options")) == {
            "on": False, "live_on": False, "short_covered_on": False}
        for p in await s.scalars(select(RiskProfile)):
            assert p.options_enabled is False and p.options_max_contracts_order == 5
            assert p.options_min_dte == 7 and p.options_max_dte == 120
            assert p.options_close_days_before == 1 and p.options_short_covered is False
        assert all(p.options_enabled is False for p in await s.scalars(select(Portfolio)))
    got = (await admin.client.get("/api/settings/app")).json()
    assert got["options"] == {"on": False, "live_on": False, "short_covered_on": False}


async def test_system_switch_set_from_settings(admin):  # noqa: F811
    c = admin.client
    switch.invalidate_options_switch()
    async with admin.sm() as s:
        assert (await switch.options_switch(s)).on is False
    r = await c.put("/api/settings/app", json={"options": {"on": True}})
    assert r.status_code == 200, r.text
    assert r.json()["options"]["on"] is True
    async with admin.sm() as s:  # the cache was invalidated by the write
        assert (await switch.options_switch(s)).on is True
    # real money and covered shorts are not switchable in phase 1
    for bad in ({"live_on": True}, {"short_covered_on": True}, {"on": "yes"}):
        assert (await c.put("/api/settings/app", json={"options": bad})).status_code == 400, bad
    items = (await c.get("/api/activity-log", params={"limit": 20})).json()
    assert any(i.get("action") == "options.switch" for i in items), items[:3]
    await c.put("/api/settings/app", json={"options": {"on": False}})
    switch.invalidate_options_switch()


async def test_profile_option_fields(admin):  # noqa: F811
    c = admin.client
    r = await c.post("/api/risk-profiles", json={"name": f"Opz-{uuid.uuid4().hex[:6]}"})
    assert r.status_code == 200, r.text
    prof = r.json()
    assert prof["options_enabled"] is False and prof["options_max_premium_trade_eur"] == "200"
    r = await c.patch(f"/api/risk-profiles/{prof['id']}", json={
        "options_enabled": True, "options_max_contracts_order": 3, "options_min_dte": 10})
    assert r.status_code == 200, r.text
    assert r.json()["options_enabled"] is True and r.json()["options_max_contracts_order"] == 3
    for bad in ({"options_min_dte": 500}, {"options_max_pct": "-1"},
                {"options_max_contracts_order": 0}, {"options_short_covered": True}):
        r = await c.patch(f"/api/risk-profiles/{prof['id']}", json=bad)
        assert r.status_code == 400, (bad, r.text)


async def test_portfolio_flag(admin):  # noqa: F811
    from smtrading.brokers.live.account import encrypt_live_config
    from smtrading.brokers.models import BrokerLink
    from smtrading.portfolios.models import Portfolio

    c = admin.client
    p = await _portfolio(c)
    assert p["options_enabled"] is False
    r = await c.patch(f"/api/portfolios/{p['id']}", json={"options_enabled": True})
    assert r.status_code == 200, r.text and r.json()["options_enabled"] is True
    assert r.json()["options_enabled"] is True

    other = await _portfolio(c)
    async with admin.sm() as s:
        link = BrokerLink(name="T212", kind="t212_demo", live_state="dry_run", health_failures=0,
                          config_encrypted=encrypt_live_config({"api_key": "K", "api_secret": "S"}))
        s.add(link)
        await s.flush()
        (await s.get(Portfolio, uuid.UUID(other["id"]))).broker_link_id = link.id
        await s.commit()
    r = await c.patch(f"/api/portfolios/{other['id']}", json={"options_enabled": True})
    assert r.status_code == 400 and "opzioni" in r.text


async def test_flagged_portfolio_not_linked_to_a_broker_without_options(admin):  # noqa: F811
    """Minor 5: a portfolio admitting options cannot be linked to eToro / Trading 212 (no
    options in their API): the link is refused until the flag is removed; Alpaca is fine."""
    from smtrading.brokers.live.account import encrypt_live_config
    from smtrading.brokers.models import BrokerLink
    from smtrading.brokers.service import link_portfolio
    from smtrading.common.errors import SMTError
    from smtrading.portfolios.models import Portfolio

    c = admin.client
    p = await _portfolio(c)
    assert (await c.patch(f"/api/portfolios/{p['id']}",
                          json={"options_enabled": True})).status_code == 200
    pid = uuid.UUID(p["id"])
    async with admin.sm() as s:
        t212 = BrokerLink(name="T212b", kind="t212_demo", live_state="dry_run",
                          health_failures=0, config_encrypted=encrypt_live_config(
                              {"api_key": "K", "api_secret": "S"}))
        s.add(t212)
        await s.flush()
        try:
            await link_portfolio(s, pid, t212.id)
            raise AssertionError("linked")
        except SMTError as e:
            assert "opzioni" in e.message and e.details.get("field") == "link_id"
        await s.rollback()
    async with admin.sm() as s:
        assert (await s.get(Portfolio, pid)).broker_link_id is None


def _alembic(url: str, *args: str) -> None:
    import subprocess

    from conftest import BACKEND_DIR

    subprocess.run(["uv", "run", "alembic", "-x", f"url={url}", *args], cwd=BACKEND_DIR,
                   check=True, capture_output=True, text=True)


async def test_0070_round_trip(fresh_db):
    import asyncio

    from sqlalchemy import text

    from smtrading.common.db import make_engine

    await asyncio.to_thread(_alembic, fresh_db, "downgrade", "0069")
    engine = make_engine(fresh_db)
    async with engine.connect() as conn:
        cols = {r[0] for r in await conn.execute(text(
            "select column_name from information_schema.columns where table_name='portfolios'"))}
        assert "options_enabled" not in cols
        assert await conn.scalar(text("select count(*) from app_settings where key='options'")) == 0
    await asyncio.to_thread(_alembic, fresh_db, "upgrade", "head")
    async with engine.connect() as conn:
        assert await conn.scalar(text("select value from app_settings where key='options'")) == {
            "on": False, "live_on": False, "short_covered_on": False}
    await engine.dispose()
