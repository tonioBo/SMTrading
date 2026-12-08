"""Per-contract fees through the admin API (spec opzioni §9): the Alpaca preset's options
rule (USD, 0.0403 per contract, both sides), `per_lot` on a hand-made rule, the 0072
migration's default."""

import uuid
from decimal import Decimal

from sqlalchemy import select
from test_admin_config import (
    _portfolio,
    admin,  # noqa: F401  (the fixture)
)

from smtrading.fees.calculator import compute_trade_fee, lots_of
from smtrading.fees.resolver import load_rules, resolve_rule
from smtrading.instruments.models import AssetClass, Instrument

D = Decimal


async def test_alpaca_preset_options_rule(admin):  # noqa: F811
    c = admin.client
    pf = await _portfolio(c)
    r = await c.post(f"/api/portfolios/{pf['id']}/fee-rule/apply-preset",
                     json={"broker_kind": "alpaca_paper"})
    assert r.status_code == 200, r.text
    rules = {x["asset_class"]: x for x in r.json()["rules"]}
    opt = rules["us_option"]
    assert (opt["currency"], opt["per_lot"], opt["pct"], opt["fixed"], opt["side"]) == (
        "USD", "0.0403", "0", "0", "both")
    assert rules[None]["per_lot"] == "0" and rules[None]["currency"] == pf["base_currency"]
    async with admin.sm() as s:
        rule = resolve_rule(await load_rules(s), portfolio_id=uuid.UUID(pf["id"]),
                            asset_class=AssetClass.us_option, side="sell")
        option = Instrument(symbol="AAPL270115C00200000", asset_class=AssetClass.us_option,
                            lot_size=D(100))
        stock = await s.scalar(select(Instrument).where(Instrument.symbol == "AAPL"))
    # 3 contracts, 450 $ of premium: 0.1209 $ -> 0.12
    assert compute_trade_fee(rule, D(450), lots_of(option, D(300))) == D("0.12")
    assert lots_of(stock, D(300)) == 0


async def test_per_lot_on_a_rule(admin):  # noqa: F811
    c = admin.client
    r = await c.post("/api/fee-rules", json={"name": f"opz-{uuid.uuid4().hex[:6]}",
                                             "scope": "asset_class", "scope_ref": "us_option",
                                             "currency": "USD", "per_lot": "0.65"})
    assert r.status_code == 200, r.text
    assert r.json()["per_lot"] == "0.65"
    rid = r.json()["id"]
    r = await c.patch(f"/api/fee-rules/{rid}", json={"per_lot": "-1"})
    assert r.status_code == 400
    r = await c.patch(f"/api/fee-rules/{rid}", json={"per_lot": None})
    assert r.status_code == 400
    listed = {x["id"]: x for x in (await c.get("/api/fee-rules")).json()}
    assert listed[rid]["per_lot"] == "0.65"
    # every seeded rule keeps per_lot 0
    assert all(x["per_lot"] == "0" for i, x in listed.items() if i != rid)


async def test_0072_round_trip(fresh_db):
    import asyncio

    from sqlalchemy import text
    from test_options_switches_db import _alembic

    from smtrading.common.db import make_engine

    await asyncio.to_thread(_alembic, fresh_db, "downgrade", "0071")
    engine = make_engine(fresh_db)
    q = text("select column_name from information_schema.columns where table_name='fee_rules'")
    async with engine.connect() as conn:
        assert "per_lot" not in {r[0] for r in await conn.execute(q)}
    await asyncio.to_thread(_alembic, fresh_db, "upgrade", "head")
    async with engine.connect() as conn:
        assert "per_lot" in {r[0] for r in await conn.execute(q)}
        assert await conn.scalar(text("select count(*) from fee_rules where per_lot <> 0")) == 0
    await engine.dispose()
