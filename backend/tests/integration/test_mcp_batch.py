"""run_backtest_batch (the Quant's backtests in a batch) and the 100-symbol portfolio
backtest with risk-budget sizing (owner decisions of 02/12), on the live fixture server
with the worker's ResearchRunner."""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from test_mcp_research import SYM, _bars, _clean, env  # noqa: F401  (env: the fixture)

from smtrading.backtest.models import Backtest
from smtrading.common.db import make_engine
from smtrading.goals.models import Goal
from smtrading.instruments.models import AssetClass, Instrument

D = Decimal
BASE = {"from_date": "2023-01-01", "to_date": "2024-12-31", "initial_cash": "10000"}
EXTRA = [f"Z{i}-USD" for i in range(100)]


async def _instruments(server, symbols):
    engine = make_engine(server.db_url)
    async with AsyncSession(engine, expire_on_commit=False) as s:
        for sym in symbols:
            s.add(Instrument(symbol=sym, name=sym, asset_class=AssetClass.crypto,
                             market="CRYPTO", currency="USD"))
        await s.commit()
    await engine.dispose()
    for sym in symbols:
        server.qs.set_bars(sym, _bars())


async def test_batch_grid_times_symbols_ranked_against_buy_and_hold(env):  # noqa: F811
    call, server = env["call"], env["server"]
    await _instruments(server, EXTRA[:2])
    syms = [SYM, *EXTRA[:2]]
    err, out = await call("run_backtest_batch", {
        **BASE, "strategy": "sma_cross", "grid": {"fast": [5, 10], "slow": [30, 60]},
        "symbols": syms, "variants": [{"strategy": "momentum", "params": {"lookback": 20}}]})
    assert not err and out["kind"] == "batch" and out["status"] == "queued", out
    assert await env["work"]() == 1
    err, run = await call("get_research", {"research_id": out["research_id"]})
    assert not err and run["status"] == "completed", run
    res = run["result"]
    assert res["variants"] == 4 * 3 + 1  # grid x symbols, then the explicit variant
    rows = res["rows"]
    assert [r["rank"] for r in rows] == list(range(1, 14))
    sharpe = [D(r["metrics"]["sharpe"]) for r in rows]
    assert sharpe == sorted(sharpe, reverse=True)
    explicit = next(r for r in rows if r["strategy"] == "momentum")
    assert explicit["symbols"] == sorted(syms)  # the top-level symbols, together
    for r in rows:
        diff = D(r["metrics"]["total_return_pct"]) - D(r["buy_and_hold_return_pct"])
        assert D(r["vs_buy_and_hold_pct"]) == diff.quantize(D(r["vs_buy_and_hold_pct"]))
        assert r["beats_buy_and_hold"] == (D(r["vs_buy_and_hold_pct"]) > 0)
    assert res["beat_buy_and_hold"] == sum(r["beats_buy_and_hold"] for r in rows)
    # the best 10 are completed backtests the agent reads with get_backtest
    ids = [r["backtest_id"] for r in rows]
    assert all(ids[:10]) and ids[10:] == [None] * 3 and res["backtest_ids"] == ids[:10]
    err, bt = await call("get_backtest", {"backtest_id": ids[0]})
    assert not err and bt["status"] == "completed" and bt["result"]["equity"], bt
    assert bt["result"]["metrics"]["sharpe"] == rows[0]["metrics"]["sharpe"]
    err, listed = await call("list_research", {"kind": "batch"})
    assert not err and listed[0]["summary"]["variants"] == 13
    _clean(run)


async def test_batch_limits_and_errors(env):  # noqa: F811
    call = env["call"]
    err, bad = await call("run_backtest_batch", {**BASE, "strategy": "sma_cross"})
    assert err and bad["details"]["field"] == "symbols", bad
    err, bad = await call("run_backtest_batch", BASE)
    assert err and bad["details"]["field"] == "variants", bad
    err, bad = await call("run_backtest_batch", {
        **BASE, "symbols": [SYM], "variants": [{"strategy": "sma_cross",
                                                "params": {"fast": 50, "slow": 10}}]})
    assert err and bad["code"] == "INVALID_ORDER", bad
    err, bad = await call("run_backtest_batch", {   # 400 combinations x 1 symbol
        **BASE, "strategy": "rsi_reversion", "symbols": [SYM],
        "grid": {"period": list(range(2, 22)), "buy_below": list(range(10, 30))}})
    assert err and bad["code"] == "RISK_LIMIT_EXCEEDED", bad
    err, bad = await call("run_backtest_batch", {
        **BASE, "strategy": "buy_and_hold", "symbols": [f"Q{i}" for i in range(101)]})
    assert err and bad["code"] == "RISK_LIMIT_EXCEEDED", bad


async def test_batch_reads_run_flags_written_in_params(env):  # noqa: F811
    """close_at_session_end / slippage_bps inside params (a real slip of the Quant on
    run_walk_forward, 01/12) are run settings: moved to the top level."""
    call = env["call"]
    err, out = await call("run_backtest_batch", {
        **BASE, "strategy": "sma_cross", "symbols": [SYM],
        "params": {"fast": 5, "slow": 30, "slippage_bps": 7}})
    assert not err, out
    await env["work"]()
    err, run = await call("get_research", {"research_id": out["research_id"]})
    assert run["result"]["slippage_bps"] == 7, run
    wf = {**BASE, "symbols": [SYM], "strategy": "rsi_reversion", "windows": 3,
          "params": {"period": 3, "buy_below": "40", "sell_above": "60",
                     "close_at_session_end": True}, "close_at_session_end": None}
    err, out = await call("run_walk_forward", wf)
    assert not err, out


async def test_portfolio_backtest_with_100_symbols_and_the_goal_risk_cap(env):  # noqa: F811
    call, server = env["call"], env["server"]
    await _instruments(server, EXTRA)
    engine = make_engine(server.db_url)
    async with AsyncSession(engine, expire_on_commit=False) as s:
        s.add(Goal(name="rischio mese", horizon="month", start_date=date(2023, 1, 1),
                   scope="portfolio", portfolio_id=server.demo_id, target_pct=D(4),
                   kind="max_loss", active=True))
        await s.commit()
    await engine.dispose()
    args = {**BASE, "portfolio_id": str(server.demo_id),
            "sleeves": [{"strategy": "momentum", "params": {"lookback": 20},
                         "symbols": EXTRA}],
            "sizing": {"risk_pct": 1, "stop_pct": 5, "max_weight_pct": 5}}
    err, out = await call("run_portfolio_backtest", args)
    assert not err, out
    await env["work"]()
    err, run = await call("get_research", {"research_id": out["research_id"]})
    assert not err and run["status"] == "completed", run
    res = run["result"]
    assert len(run["symbols"]) == 100
    assert res["total_risk_source"] == "portfolio_goal"
    assert D(res["sizing"]["max_total_risk_pct"]) == 4
    assert res["sizing"]["max_positions"] is None
    assert res["metrics"]["refused_max_positions"] == 0
    assert res["metrics"]["refused_risk_budget"] > 0  # the 4% budget binds with 100 names
    err, bad = await call("run_portfolio_backtest", {
        **args, "sleeves": [{"strategy": "momentum", "symbols": [*EXTRA, SYM]}]})
    assert err and bad["code"] == "RISK_LIMIT_EXCEEDED", bad


@pytest.mark.parametrize("n", [100])
async def test_batch_accepts_100_symbols(env, n):  # noqa: F811
    call, server = env["call"], env["server"]
    await _instruments(server, EXTRA[:n])
    err, out = await call("run_backtest_batch", {
        **BASE, "strategy": "buy_and_hold", "symbols": EXTRA[:n]})
    assert not err, out
    await env["work"]()
    err, run = await call("get_research", {"research_id": out["research_id"]})
    assert not err and run["status"] == "completed" and run["result"]["variants"] == n, run
    engine = make_engine(server.db_url)
    async with AsyncSession(engine, expire_on_commit=False) as s:
        from sqlalchemy import func, select
        assert await s.scalar(select(func.count()).select_from(Backtest)) == 10
    await engine.dispose()
