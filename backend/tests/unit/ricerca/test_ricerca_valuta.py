"""One family evaluated with every anti-luck check, on synthetic bars (no I/O)."""

import random
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from smtrading.backtest import research
from smtrading.backtest.runner import zero_fee_rule
from smtrading.marketdata.types import Bar
from smtrading.ricerca import valuta
from smtrading.ricerca.spazio import Famiglia

D = Decimal
T0 = datetime(2019, 1, 1, tzinfo=UTC)


CYCLE = (-2, -2, 1, 1, 1, 1)  # two down days, four up days: RSI(2) is 0 at the trough and 100 after two ups


def saw(n: int, seed: int, amp: float = 1.0) -> list[Bar]:
    """A deterministic dip-and-recover cycle around 100 (tiny noise): RSI(2) mean reversion earns on it whatever
    its thresholds, buy-and-hold does not."""
    rnd = random.Random(seed)
    out, level, prev = [], 100.0, 100.0
    for i in range(n):
        level += amp * CYCLE[i % len(CYCLE)]
        c = level + rnd.gauss(0, 0.05)
        out.append(Bar(T0 + timedelta(days=i), D(f"{prev:.4f}"), D(f"{max(prev, c) + 0.1:.4f}"),
                       D(f"{min(prev, c) - 0.1:.4f}"), D(f"{c:.4f}"), D(1000)))
        prev = c
    return out


def trend(n: int) -> list[Bar]:
    return [Bar(T0 + timedelta(days=i), D(100 + i), D(101 + i), D(99 + i), D(100 + i), D(1000))
            for i in range(n)]


def dati(barre: dict[str, list[Bar]]) -> valuta.Dati:
    return valuta.Dati(barre=barre, commissioni={s: zero_fee_rule() for s in barre},
                       lotti={s: D(1) for s in barre}, slippage_bps=5)


def fam(simboli, griglia=None, base=None, strategia="rsi_reversion", genitore=None) -> Famiglia:
    return Famiglia(chiave="sug|test", tipo="suggerita", strategia=strategia,
                    base=base or {"period": 2, "buy_below": D(20), "sell_above": D(80)},
                    griglia=griglia or {"buy_below": [D(20), D(25), D(30), D(35)],
                                        "sell_above": [D(70), D(75), D(80)]},
                    simboli=tuple(simboli), valuta="EUR", portafoglio_id=None, genitore_ref=None,
                    genitore_params=genitore, ricetta={}, nome="prova")


GOOD = {s: saw(1200, i) for i, s in enumerate(("A", "B", "C"))}


@pytest.fixture(scope="module")
def good():
    return valuta.valuta_famiglia(fam(GOOD), dati(GOOD), valuta.Precedenti(0, 0.0, 0.0))


def test_good_family_passes_all_checks(good):
    assert not good.insufficiente
    assert good.candidato is not None, (good.motivo, good.controlli)
    assert all(v is not False for v in good.controlli.values())
    assert good.controlli["batte_originale"] is None  # no parent
    assert good.n == good.combinazioni == len(good.prove)
    c = good.candidato
    assert c["oos"]["trades"] >= 30 and c["dsr"] >= 0.95
    assert c["finestre_positive"].endswith("/6")
    assert set(c["per_simbolo"]) == {"A", "B", "C"}


def test_isolated_peak_fails_plateau(monkeypatch):
    real = research.run_param_sweep

    def spiky(*a, **kw):
        out = real(*a, **kw)
        top = out["rows"][0]
        top["metrics"] = {**top["metrics"], "sharpe": D(9)}
        top["neighbour_median"] = D(1)
        return out

    monkeypatch.setattr(valuta.research, "run_param_sweep", spiky)
    out = valuta.valuta_famiglia(fam(GOOD), dati(GOOD), valuta.Precedenti(0, 0.0, 0.0))
    assert out.candidato is None
    assert out.controlli["plateau"] is False
    assert "picco isolato" in out.motivo


def test_dsr_counts_previous_tries(good):
    s = good.candidato["sharpe"]
    many = valuta.Precedenti(n=1_000_000, somma=0.0, somma2=1_000_000 * (s * s) * 4)
    out = valuta.valuta_famiglia(fam(GOOD), dati(GOOD), many)
    assert out.controlli["dsr"] is False
    assert out.candidato is None
    assert "prove" in out.motivo


def test_one_symbol_carries_it():
    barre = {"A": saw(1200, 1), "B": trend(1200), "C": trend(1200)}
    out = valuta.valuta_famiglia(fam(barre), dati(barre), valuta.Precedenti(0, 0.0, 0.0))
    assert out.candidato is None
    assert out.controlli.get("simboli") is False or out.controlli.get("concentrazione") is False \
        or out.controlli.get("plateau") is False


def test_short_history_is_insufficient_not_dead():
    barre = {"A": saw(200, 1)}
    out = valuta.valuta_famiglia(fam(barre), dati(barre), valuta.Precedenti(0, 0.0, 0.0))
    assert out.insufficiente and out.candidato is None and out.prove == []


def test_beats_parent_checked_for_messa_a_punto(good):
    parent = {"period": 2, "buy_below": D(20), "sell_above": D(80)}
    out = valuta.valuta_famiglia(fam(GOOD, genitore=parent), dati(GOOD), valuta.Precedenti(0, 0.0, 0.0))
    assert out.controlli["batte_originale"] in (True, False)
    if out.candidato is not None:
        assert out.candidato["genitore_oos"] is not None


def test_posizioni_and_correlazione():
    b = saw(300, 3)
    p = {"period": 2, "buy_below": D(20), "sell_above": D(80)}
    pos = valuta.posizioni("rsi_reversion", p, b)
    assert len(pos) == 300 and set(pos) <= {0, 1} and 0 < sum(pos) < 300
    assert valuta.correlazione(pos, pos) == pytest.approx(1)
    assert valuta.correlazione(pos, [1 - x for x in pos]) == pytest.approx(-1)
    assert valuta.correlazione(pos, [1] * 300) == 0
    assert valuta.posizioni("buy_and_hold", {}, b) == [1] * 300


def test_history_too_short_for_the_walk_forward_warmup_is_insufficient():
    """~600 bars with an SMA 200 filter in the grid: the early windows cannot warm up; «dati insufficienti», never
    «non funziona» (review: a 2-3 year history must not be published as dead)."""
    short = {s: saw(600, i) for i, s in enumerate(("A", "B", "C"))}
    f = fam(short, griglia={"buy_below": [D(20), D(25), D(30)], "sell_above": [D(70), D(80)],
                            "sma_filter": [0, 200]})
    out = valuta.valuta_famiglia(f, dati(short), valuta.Precedenti(0, 0.0, 0.0))
    assert out.insufficiente and out.candidato is None and "insufficienti" in out.motivo


def test_candidate_fixed_params_out_of_sample(good):
    """The candidate's own parameters run through the same windows: «fuori campione» of what will be traded."""
    c = good.candidato
    fixed = c["oos_parametri"]
    assert fixed["trades"] > 0 and "cagr_pct" in fixed
    assert c["media_operazione"] == fixed.get("mean_trade_pnl")


@pytest.mark.parametrize(("cambia", "atteso"), [
    ({"trades": 10}, "solo 10 operazioni"),
    ({"mean_trade_pnl": D("-11.99")}, "in media in perdita"),
    ({"mean_trade_pnl": None}, "in media in perdita"),
    ({"total_return_pct": D("-1")}, "risultato negativo"),
    ({"max_drawdown_pct": D("15.1")}, "perdita massima 15,1%"),
])
def test_the_version_that_would_trade_is_judged_too(monkeypatch, cambia, atteso):
    """RIC-2 (13/12/2026): the re-tuning procedure had 1,128 trades out of sample, the version sent to the test
    portfolio 10, nine of them losing, and no check looked at it."""
    real = research.run_walk_forward

    def finto(bars, strategia, params, grid, **kw):
        out = real(bars, strategia, params, grid, **kw)
        if strategia == "rsi_reversion" and not grid:  # the chosen parameters, fixed
            out["oos_metrics"] = {**out["oos_metrics"], **cambia}
        return out

    monkeypatch.setattr(research, "run_walk_forward", finto)
    e = valuta.valuta_famiglia(fam(GOOD), dati(GOOD), valuta.Precedenti(0, 0.0, 0.0))
    assert e.candidato is None
    assert e.controlli["versione_scelta"] is False
    assert [k for k, v in e.controlli.items() if v is False] == ["versione_scelta"]
    assert e.motivo.startswith("la versione scelta") and atteso in e.motivo


@pytest.fixture
def warm200(monkeypatch):
    """A family whose longest indicator needs 200 bars (on the saw an SMA 200 filter would never buy)."""
    monkeypatch.setattr(valuta, "_riscaldamento", lambda f: 200)


def test_a_late_symbol_does_not_make_the_family_insufficient(warm200):
    """One symbol listed later than the others (12/12/2026: MEUD.PA, IVG.MI) is left out of the windows it cannot
    warm up in, and still counts in the «60% of the symbols» check."""
    late = {s: saw(1400, i) for i, s in enumerate(("A", "B", "C", "D"))}
    late["D"] = late["D"][-250:]
    out = valuta.valuta_famiglia(fam(late), dati(late), valuta.Precedenti(0, 0.0, 0.0))
    assert not out.insufficiente, out.motivo
    assert out.candidato is not None, (out.motivo, out.controlli)
    c = out.candidato
    assert c["finestre_per_simbolo"]["A"] == 6 and c["finestre_per_simbolo"]["D"] < 6
    assert set(c["per_simbolo"]) == {"A", "B", "C", "D"}


def test_symbols_never_seen_out_of_sample_count_against_the_family(warm200):
    late = {s: saw(1400, i) for i, s in enumerate(("A", "B", "C", "D", "E"))}
    late["D"], late["E"] = late["D"][-150:], late["E"][-150:]  # never warm
    out = valuta.valuta_famiglia(fam(late), dati(late), valuta.Precedenti(0, 0.0, 0.0))
    assert not out.insufficiente
    assert out.controlli["simboli"] is True  # exactly 3 of 5 = 60%
    late["C"] = late["C"][-150:]
    out = valuta.valuta_famiglia(fam(late), dati(late), valuta.Precedenti(0, 0.0, 0.0))
    assert out.insufficiente and out.prove == []  # 2 of 5 could never pass: not enough data, not «non funziona»


def test_timeline_starts_when_the_indicators_are_warm(warm200):
    """No try trades before the longest indicator is warm, and the warm-up bars do not lengthen the DSR's T."""
    barre = {s: saw(1400, i) for i, s in enumerate(("A", "B", "C"))}
    out = valuta.valuta_famiglia(fam(barre), dati(barre), valuta.Precedenti(0, 0.0, 0.0))
    assert out.candidato["dal"] == barre["A"][200].ts
    assert out.candidato["barre"] == 1200
