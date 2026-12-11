"""The `combinata` built-in type (Ricerca notturna): an entry piece × an exit piece, a close-based stop and a time
exit, the trend / volatility filters inside its state machine; a full member of the strategies (probes, twins)."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from smtrading.backtest import combinata, strategies, strategy_types
from smtrading.backtest.engine import run_backtest
from smtrading.common.errors import SMTError
from smtrading.fees.calculator import FeeRuleData
from smtrading.fees.models import FeeScope, FeeSide
from smtrading.marketdata.types import Bar

D = Decimal
T0 = datetime(2024, 1, 1, tzinfo=UTC)
DAY = timedelta(days=1)


def rule() -> FeeRuleData:
    from uuid import uuid4
    return FeeRuleData(
        id=uuid4(), scope=FeeScope.global_, scope_ref=None, side=FeeSide.both,
        currency="EUR", fixed=D(0), pct=D(0), min_fee=None, max_fee=None, tiers=None,
        fx_pct=D(0), priority=0, active=True, created_at=T0,
    )


def bars(rows) -> list[Bar]:
    """rows: close, or (open, close); high/low = max/min of the two."""
    out = []
    for i, r in enumerate(rows):
        o, c = (r, r) if not isinstance(r, tuple) else r
        o, c = D(str(o)), D(str(c))
        out.append(Bar(T0 + DAY * i, o, max(o, c), min(o, c), c, D(1)))
    return out


def test_defaults_and_choices():
    p = strategies.validate_params("combinata", {})
    assert p["entrata"] == "rsi" and p["uscita"] == "media" and p["stop_pct"] == 0
    assert "combinata" in strategies.STRATEGIES
    with pytest.raises(SMTError):
        strategies.validate_params("combinata", {"entrata": "magia"})
    with pytest.raises(SMTError):
        strategies.validate_params("combinata", {"uscita": "nessuna"})
    ok = strategies.validate_params("combinata", {"uscita": "nessuna", "max_giorni": 5})
    assert ok["max_giorni"] == 5
    assert strategies.normalize_value("combinata", "entrata", "ibs") == "ibs"


def test_state_machine_stop():
    # ribasso 2: two lower closes → buy at bar 2; entry next open (bar 3 open 98); bar 4 closes 7% under it
    rows = [100, 99, 98, (98, 98), (98, 91), 92, 93]
    p = {"entrata": "ribasso", "e_periodo": 2, "uscita": "nessuna", "stop_pct": 6}
    sig = strategies.signals(bars(rows), "combinata", p)
    assert sig[2] == "buy"
    assert sig[4] == "sell"
    assert "buy" not in sig[3:5]


def test_state_machine_time_exit_and_no_rebuy_before_exit():
    rows = [100, 99, 98, 97, 96, 95, 94, 93]
    p = {"entrata": "ribasso", "e_periodo": 2, "uscita": "nessuna", "max_giorni": 3}
    sig = strategies.signals(bars(rows), "combinata", p)
    assert sig[2] == "buy"
    # held from bar 3: the 3rd held bar is bar 5
    assert sig[3:6] == ["hold", "hold", "sell"]
    assert sig[6] == "buy"  # flat again: the entry condition still holds


def test_engine_round_trip():
    rows = [100 - (i % 10) for i in range(80)]
    p = {"entrata": "ribasso", "e_periodo": 3, "uscita": "massimo_prec"}
    sig = strategies.signals(bars(rows), "combinata", p)
    out = run_backtest({"X": bars(rows)}, "combinata", p, initial_cash=D(4000), fee_rule=rule(),
                       slippage_bps=0, lot_by_symbol={"X": D(1)})
    buys = sum(1 for s in sig[:-1] if s == "buy")
    assert out["metrics"]["trades"] >= 1
    assert out["metrics"]["trades"] <= buys


def test_filter_inside_keeps_state_flat():
    rows = [100, 99, 98, 97, 120, 121]
    p = {"entrata": "ribasso", "e_periodo": 2, "uscita": "media", "u_periodo": 2, "sma_filter": 3}
    sig = strategies.signals(bars(rows), "combinata", p)
    assert "buy" not in sig  # always under the SMA(3) while falling


def test_probes_and_description():
    b = bars([100 - i for i in range(40)])
    p = strategies.validate_params("combinata", {"entrata": "rsi", "e_periodo": 2, "e_soglia": 10})
    e = strategy_types.entry("combinata", p, b)
    assert "RSI 2" in e.indicator and e.direction == "below"
    x = strategy_types.exit_rule("combinata", p, b)
    assert "media 5" in x.rule
    none = strategies.validate_params("combinata", {"uscita": "nessuna", "stop_pct": 6})
    assert strategy_types.exit_rule("combinata", none, b).value is None
    text = combinata.descrivi(strategies.validate_params(
        "combinata", {"entrata": "rsi", "e_periodo": 2, "e_soglia": 10, "stop_pct": 6,
                      "max_giorni": 10, "sma_filter": 200}))
    assert text == ("Entrata RSI 2 sotto 10 · uscita chiusura sopra media 5 · stop 6% · al massimo 10 giorni"
                    " · filtro trend SMA 200")


def test_ric_ref_attributed():
    from smtrading.strategies.attribution import _ref
    assert _ref("RIC-12") == "RIC-12"


def test_twins_plans_accept_combinata():
    import uuid
    from types import SimpleNamespace

    from smtrading.twins.evaluate import plans_for
    pid = uuid.uuid4()
    a = SimpleNamespace(ref="RIC-1", name="x", type="combinata",
                        params={"entrata": "ibs", "e_soglia": 20}, timeframe="1d", symbols=["AAPL"],
                        portfolios=[SimpleNamespace(id=pid)])
    plans, notes = plans_for([a], pid)
    assert [p.ref for p in plans] == ["RIC-1"] and not notes
