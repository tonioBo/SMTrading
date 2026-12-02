"""get_short_check / get_trend_status: Neurograph's answer mapped to the tool's result; get_bracket_odds' cost_bp."""

import pytest

from smtrading.common.errors import SMTError
from smtrading.mcp.tools_bracket import _cost_bp
from smtrading.mcp.tools_short import short_answer
from smtrading.mcp.tools_trend import trend_answer

SHORT = {"simbolo": "AAPL", "semaforo": "rosso",
         "pericoli": [{"nome": "volatilita", "acceso": True, "valore": 0.91, "soglia": 0.8, "perche": "più volatile"},
                      {"nome": "utili", "acceso": True, "valore": None, "soglia": "15 giorni", "perche": "trimestrale"}],
         "volatilita21_pct": 61.5, "percentile_volatilita": 0.91, "titoli_confronto": 826,
         "utili_entro_15_giorni": "2026-12-10", "utili_noti": True, "al": "2026-12-01", "nota": "nota"}
TREND = {"sopra": False, "distanza_pct": -3.5, "media200": 101.2, "giorni_dall_incrocio": None, "giorni_osservati": 280,
         "incroci_ultimo_anno": 7, "al": "2026-12-01", "nota": "contesto"}


def test_short_mapping():
    out = short_answer("AAPL", SHORT)
    assert out["light"] == "red" and out["vol21_pct"] == 61.5 and out["vol_percentile"] == 0.91
    assert out["dangers"] == [
        {"name": "volatility", "on": True, "value": 0.91, "threshold": 0.8, "why_it": "più volatile"},
        {"name": "earnings", "on": True, "value": None, "threshold": "15 giorni", "why_it": "trimestrale"}]
    assert out["earnings_within_15_days"] == "2026-12-10" and out["earnings_known"] is True
    assert out["stocks_compared"] == 826 and out["as_of"] == "2026-12-01" and out["note_it"] == "nota"
    assert "never says a short will profit" in out["note"]


@pytest.mark.parametrize(("light", "want"), [("verde", "green"), ("giallo", "yellow"), ("rosso", "red")])
def test_short_lights(light, want):
    assert short_answer("X", {**SHORT, "semaforo": light})["light"] == want


def test_short_no_earnings():
    out = short_answer("X", {**SHORT, "utili_entro_15_giorni": None, "utili_noti": False})
    assert out["earnings_within_15_days"] is None and out["earnings_known"] is False


@pytest.mark.parametrize("bad", [{"semaforo": "blu"}, {"pericoli": None}, {"titoli_confronto": "molti"},
                                 {"volatilita21_pct": "x"}])
def test_short_unexpected_shape(bad):
    with pytest.raises((KeyError, TypeError, ValueError)):
        short_answer("X", {**SHORT, **bad})


def test_trend_mapping():
    out = trend_answer("SPY", TREND)
    assert {k: v for k, v in out.items() if k != "note"} == {
        "symbol": "SPY", "above_200d": False, "distance_pct": -3.5, "ma200": 101.2, "days_since_cross": None,
        "days_observed": 280, "crosses_last_year": 7, "as_of": "2026-12-01", "note_it": "contesto"}
    assert "never an order signal" in out["note"]


def test_trend_unexpected_shape():
    with pytest.raises(KeyError):
        trend_answer("SPY", {k: v for k, v in TREND.items() if k != "media200"})


@pytest.mark.parametrize(("v", "want"), [(None, None), ("", None), (0, 0.0), (1, 1.0), ("2.5", 2.5), (200, 200.0)])
def test_cost_bp(v, want):
    assert _cost_bp(v) == want


@pytest.mark.parametrize("v", [-0.1, 200.01, "abc", "nan", "inf", True])
def test_cost_bp_refused(v):
    with pytest.raises(SMTError):
        _cost_bp(v)
