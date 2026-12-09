"""Owner 09/12, «Opzioni prova»: a hidden test portfolio (live, simulated, outside the
totals, not exported, not the Laboratorio nor a twin: `hidden_portfolio_ids`) appears only
on its own pages and the configuration pickers. Not in the mode banner, the goals'
«Modelli», nor Riconciliazione's main list (flagged `hidden` there: the web app puts it in a
collapsed group), unless a check found a difference. `/api/portfolios?all=1` flags it
`hidden` for the pickers (goals, agents, campaigns)."""

from decimal import Decimal

import test_reconciliation as recon  # the fake broker account (registers fake_recon)
from sqlalchemy import select
from test_admin_reconciliation import api  # noqa: F401 (the fixture)

from smtrading.brokers.service import create_link, link_portfolio
from smtrading.events import discard_post_commit
from smtrading.portfolios.models import Portfolio, hidden_portfolio_ids
from smtrading.portfolios.service import create_portfolio

D = Decimal


async def _hidden(sm, name="Opzioni prova", *, linked: bool = False):
    """A portfolio like «Opzioni prova» (optionally on a fake paper link); returns its id."""
    async with sm() as s:
        p = await create_portfolio(s, name=name, initial_cash=D(10000))
        p.in_totals = False
        if linked:
            link = await create_link(s, f"L-{name}", "fake_recon", {})
            await link_portfolio(s, p.id, link.id)
        discard_post_commit(s)
        await s.commit()
        return str(p.id)


async def test_hidden_portfolio_ids_is_only_the_test_portfolio(api):  # noqa: F811
    pid = await _hidden(api.sm)
    async with api.sm() as s:
        lab = await create_portfolio(s, name="Lab", initial_cash=D(1))
        lab.in_totals, lab.lab = False, True
        exported = await create_portfolio(s, name="Esportato", initial_cash=D(1))
        exported.in_totals, exported.neurograph_export = False, True
        discard_post_commit(s)
        await s.commit()
        ids = {str(i) for i in await s.scalars(select(Portfolio.id).where(
            Portfolio.id.in_(hidden_portfolio_ids())))}
    assert ids == {pid}


async def test_mode_banner_leaves_the_hidden_portfolio_out(api):  # noqa: F811
    before = (await api.admin.get("/api/dashboard/modes")).json()
    await _hidden(api.sm)
    assert (await api.admin.get("/api/dashboard/modes")).json() == before


async def test_portfolio_list_flags_it_hidden(api):  # noqa: F811
    pid = await _hidden(api.sm)
    rows = {p["id"]: p for p in (await api.admin.get("/api/portfolios?all=1")).json()}
    assert rows[pid]["hidden"] is True
    assert rows[str(api.pid)]["hidden"] is False
    assert (await api.admin.get(f"/api/portfolios/{pid}")).json()["hidden"] is True


async def test_goal_templates_leave_the_hidden_portfolio_out(api):  # noqa: F811
    pid = await _hidden(api.sm)
    templates = (await api.admin.get("/api/goals/templates")).json()
    pids = {t["body"]["portfolio_id"] for t in templates}
    assert str(api.pid) in pids and pid not in pids
    assert not any("Opzioni prova" in t["label"] for t in templates)


async def test_reconciliation_hides_it_unless_a_difference(api):  # noqa: F811
    pid = await _hidden(api.sm, linked=True)
    rows = {p["portfolio_id"]: p for p in
            (await api.admin.get("/api/reconciliation")).json()["portfolios"]}
    assert rows[pid]["hidden"] is True and rows[str(api.pid)]["hidden"] is False

    recon.ACCOUNT.positions = {"MSFT": D(3)}  # the broker holds what we don't: mismatch
    r = await api.admin.post("/api/reconciliation/run", json={"portfolio_id": pid})
    assert r.status_code == 200, r.text
    row = next(p for p in r.json()["portfolios"] if p["portfolio_id"] == pid)
    assert row["latest"]["status"] == "mismatch" and row["hidden"] is False
    assert (await api.admin.get(f"/api/reconciliation/{pid}")).json()["hidden"] is False
