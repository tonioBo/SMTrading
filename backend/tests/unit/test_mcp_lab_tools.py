"""The lab tools (mcp.tools_lab): who may call them, the code checks, the status shape."""

from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest

from smtrading.common.errors import ErrorCode, SMTError
from smtrading.lab.criteria import Criteria
from smtrading.lab.lifecycle import LabState
from smtrading.mcp.roles import FORBIDDEN, ROLE_LABELS, ROLE_TOOLS, allowed, role_of
from smtrading.mcp.tools_lab import CODE_MAX_BYTES, check_code, slots_free, strategy_view

LAB_TOOLS = {"run_lab_backtest", "run_lab_holdout", "get_lab_status", "get_lab_code"}
CODE = "def signals(data):\n    return {}\n"


def test_only_experimenter_runs_lab():
    assert role_of("Sperimentatore") == "experimenter"
    assert ROLE_LABELS["experimenter"] == "Sperimentatore"
    assert LAB_TOOLS <= ROLE_TOOLS["experimenter"]
    for role in ROLE_TOOLS:
        runs = allowed(role, "run_lab_backtest"), allowed(role, "run_lab_holdout")
        assert runs == ((True, True) if role == "experimenter" else (False, False)), role
    readers = {r for r in ROLE_TOOLS if allowed(r, "get_lab_status")}
    assert readers == {"experimenter", "ceo", "risk_manager", "portfolio_manager"}
    assert {r for r in ROLE_TOOLS if allowed(r, "get_lab_code")} == {"experimenter", "ceo"}


def test_experimenter_never_places_orders():
    tools = ROLE_TOOLS["experimenter"]
    assert {"place_order", "close_position", "send_telegram", "set_trading_halt"} <= FORBIDDEN[
        "experimenter"]
    assert not tools & FORBIDDEN["experimenter"]
    assert {"preview_order", "get_active_signals", "log_decision", "get_backtest",
            "run_walk_forward", "get_price_history", "get_macro_history"} <= tools
    assert "run_backtest" not in tools and "run_param_sweep" not in tools


def test_check_code():
    check_code(CODE)
    for bad, field in (("", "code"), ("x = 1\n", "code"), (None, "code"),
                       (CODE + "#" * CODE_MAX_BYTES, "code")):
        with pytest.raises(SMTError) as e:
            check_code(bad)
        assert e.value.code == ErrorCode.INVALID_ORDER and e.value.details["field"] == field


def test_lab_status_shapes():
    at = datetime(2026, 11, 2, 18, tzinfo=UTC)
    crit = Criteria(trading_days=3, closed_trades=0, net_pnl_eur=Decimal(0),
                    max_drawdown_pct=Decimal(0), live_mean_per_trade=None,
                    holdout_mean_per_trade=None, live_vs_holdout=None,
                    nights_without_signals=1)

    row = SimpleNamespace(
        ref="LAB-3", sha256="a" * 64, created_at=at, last_backtest_id=None,
        holdout_backtest_id=None,
        declaration={"universe": ["AAPL"], "description": "Compra AAPL quando sale da tre giorni",
                     "sets": ["bars_1d"], "macro_series": [], "warmup_days": 0, "stop_pct": None})

    out = strategy_view(row, LabState("LAB-3", "sperimentale", at, history=[("sperimentale", at)]),
                        crit, date(2026, 11, 4), 1)
    assert out["ref"] == "LAB-3" and out["status"] == "sperimentale" and out["active"] is True
    assert out["universe"] == ["AAPL"] and out["description"].startswith("Compra")
    assert out["criteria"] is crit and out["last_signals_day"] == date(2026, 11, 4)
    assert out["nights_without_signals"] == 1
    fresh = strategy_view(row, None, None, None, 0)
    assert fresh["status"] == "in_prova" and fresh["active"] is False
    assert fresh["criteria"] is None and fresh["last_signals_day"] is None

    s = lambda st, over=False: LabState("LAB-1", st, at, over_cap=over)
    assert slots_free({"a": s("sperimentale"), "b": s("new"), "c": s("sperimentale", True)}) == 4
    assert slots_free({str(i): s("sperimentale") for i in range(5)}) == 0


def test_active_signals_of_a_lab_strategy():
    """get_active_signals on LAB rows: the code's nightly entry and exit, in words."""
    import uuid

    from smtrading.mcp.tools_signals import active_signals

    pid = uuid.uuid4()
    portfolio = SimpleNamespace(id=pid, name="Laboratorio", code="LAB")
    exit_ = {"rule": "Segnale d'uscita del codice", "value": None, "threshold": None,
             "distance": None, "triggered": True}
    body = {"as_of": "2026-12-02T21:50:00+00:00", "portfolios": [{
        "portfolio_id": str(pid), "strategies": [{
            "ref": "LAB-3", "name": "Compra dopo tre giorni di calo", "type": "lab",
            "timeframe": "1d", "status": "ok", "symbols": [
                {"symbol": "AAA", "triggered_now": True, "triggered_closed": True,
                 "value_now": None, "value_closed": None, "indicator": None, "direction": None,
                 "as_of": "2026-12-02T00:00:00+00:00", "position": None, "exit": None,
                 "open_entry": False},
                {"symbol": "BBB", "triggered_now": False, "triggered_closed": False,
                 "value_now": None, "value_closed": None, "as_of": "2026-12-02T00:00:00+00:00",
                 "position": {"qty": "2", "avg_price": "50"}, "exit": exit_,
                 "open_entry": False}]}]}]}
    [p] = active_signals(body, {str(pid): portfolio})["portfolios"]
    by = {s["symbol"]: s for s in p["signals"]}
    assert by["AAA"]["side"] == "entry" and by["AAA"]["rule"] == "Segnale d'ingresso del codice"
    assert by["AAA"]["on"] == "nightly signal" and by["AAA"]["held"] is False
    assert by["BBB"]["side"] == "exit" and by["BBB"]["rule"] == "Segnale d'uscita del codice"
    assert by["BBB"]["on"] == "nightly signal" and by["BBB"]["qty"] == "2"


def test_backtest_summary_for_the_ceo():
    """get_lab_status carries a short summary of the last development run and of the
    hold-out run, so the CEO judges without get_backtest (owner only)."""
    from smtrading.backtest.models import BacktestStatus
    from smtrading.mcp.tools_lab import backtest_summary

    assert backtest_summary(None) is None
    done = SimpleNamespace(
        id="b1", status=BacktestStatus.completed, start=datetime(2023, 1, 2, tzinfo=UTC),
        end=datetime(2025, 12, 1, tzinfo=UTC), error=None, params={"kind": "sviluppo"},
        result={"metrics": {"total_return_pct": "12.5", "trades": 40}, "trades": [1, 2, 3]})
    assert backtest_summary(done) == {
        "backtest_id": "b1", "kind": "sviluppo", "status": "completed",
        "from_date": date(2023, 1, 2), "to_date": date(2025, 12, 1),
        "metrics": {"total_return_pct": "12.5", "trades": 40}, "error": None}
    failed = SimpleNamespace(
        id="b2", status=BacktestStatus.failed, start=datetime(2025, 12, 2, tzinfo=UTC),
        end=datetime(2026, 12, 1, tzinfo=UTC), error="la strategia usa informazioni future",
        params={"kind": "holdout"}, result=None)
    out = backtest_summary(failed)
    assert out["status"] == "failed" and out["metrics"] is None
    assert out["error"] == "la strategia usa informazioni future" and out["kind"] == "holdout"

    at = datetime(2026, 11, 2, 18, tzinfo=UTC)
    row = SimpleNamespace(ref="LAB-3", sha256="a" * 64, created_at=at, last_backtest_id="b1",
                          holdout_backtest_id="b2", declaration={"universe": ["AAPL"]})
    view = strategy_view(row, None, None, None, 0, development=backtest_summary(done),
                         holdout=backtest_summary(failed))
    assert view["development"]["metrics"]["trades"] == 40
    assert view["holdout"]["status"] == "failed"
    assert strategy_view(row, None, None, None, 0)["development"] is None
