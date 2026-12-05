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
