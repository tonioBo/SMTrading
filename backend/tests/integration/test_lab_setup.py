"""`lab-setup`: the Laboratorio portfolio (spec 2026-12-05 §5), created once, idempotent."""

import argparse
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.cli import run_command
from smtrading.common.db import make_engine
from smtrading.engine.quotesource import FakeMarketData
from smtrading.portfolios.models import Portfolio
from smtrading.portfolios.service import get_cash_balances
from smtrading.risk.models import RiskProfile
from smtrading.seed import run_seed


async def test_lab_setup_creates_the_laboratorio_once(fresh_db):
    sm = async_sessionmaker(make_engine(fresh_db), expire_on_commit=False)
    async with sm() as s:
        await run_seed(s)
        await s.commit()
    args = argparse.Namespace(command="lab-setup")
    code, out = await run_command(args, sm, FakeMarketData(), None)
    assert code == 0, out
    code, again = await run_command(args, sm, FakeMarketData(), None)
    assert code == 0, again
    async with sm() as s:
        [p] = (await s.scalars(select(Portfolio).where(Portfolio.lab.is_(True)))).all()
        assert (p.name, p.code, p.in_totals, p.broker_link_id) == ("Laboratorio", "LAB", False, None)
        assert (await get_cash_balances(s, p.id))["EUR"] == Decimal(20000)
        profile = await s.get(RiskProfile, p.risk_profile_id)
        assert "Moderato" in profile.name
