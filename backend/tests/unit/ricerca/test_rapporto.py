"""The morning Telegram text of the Ricerca notturna (Italian numbers, top 3, warnings)."""

from datetime import UTC, date, datetime
from types import SimpleNamespace

from smtrading.ricerca import rapporto


def _cand(ref, dsr, cagr="9.43", sharpe="1.318", fin="5/6"):
    return SimpleNamespace(ref=ref, nome=f"Strategia {ref}", dsr=dsr,
                           metriche={"oos": {"cagr_pct": cagr, "sharpe": sharpe}, "finestre_positive": fin})


def _notte(**kw):
    base = {"notte": date(2026, 12, 14), "stato": "completata", "famiglie": 140, "combinazioni": 5230,
            "candidate": 4, "scartate": 120, "secondi": 7 * 3600 + 600, "avvisi": [],
            "inizio": datetime(2026, 12, 14, 21, 30, tzinfo=UTC),
            "fine": datetime(2026, 12, 15, 4, 40, tzinfo=UTC)}
    base.update(kw)
    return SimpleNamespace(**base)


def test_rapporto_text():
    cands = [_cand("RIC-1", 0.96), _cand("RIC-2", 0.99, cagr="-1.5"), _cand("RIC-3", 0.97), _cand("RIC-4", 0.95)]
    t = rapporto.testo(_notte(), cands, 120, [_cand("RIC-0", 0.98)])
    assert t.startswith("Ricerca notturna del 14/12")
    assert "140 famiglie" in t and "5.230 combinazioni" in t and "7 h 10 min" in t
    assert "+9,4%/anno" in t and "-1,5%/anno" in t and "5 finestre su 6 positive" in t
    assert "Sharpe 1,32" in t and "DSR 0,99" in t
    # top 3 by DSR: RIC-2, RIC-0? no: RIC-0 is a proposal; candidates RIC-2, RIC-3, RIC-1
    lines = [ln for ln in t.splitlines() if ln[:2] in ("1.", "2.", "3.", "4.")]
    assert [ln.split()[1] for ln in lines] == ["RIC-2", "RIC-3", "RIC-1"]
    assert "scartate 120" in t and "Proposte al CEO: RIC-0" in t


def test_rapporto_warning_and_interrupted():
    t = rapporto.testo(_notte(stato="interrotta", candidate=12,
                              avvisi=["controlli forse troppo larghi: 12 candidate in una notte"]), [], 3, [])
    assert "Attenzione: controlli forse troppo larghi" in t
    assert "interrotta" in t and "Nessuna candidata nuova" in t


def test_rapporto_shows_comparisons_and_drawdown():
    c = _cand("RIC-7", 0.97)
    c.metriche["oos"]["max_drawdown_pct"] = "8.25"
    c.metriche["genitore_oos"] = {"cagr_pct": "4.1"}
    c.metriche["compra_tieni_oos"] = {"cagr_pct": "6.2"}
    t = rapporto.testo(_notte(), [c], 0, [])
    assert "calo massimo 8,3%" in t and "originale +4,1%/anno" in t and "compra e tieni +6,2%/anno" in t


def test_the_number_shown_is_the_one_out_of_sample_for_the_choice_too():
    """`oos_parametri` are parameters chosen on the whole history: never shown as the candidate's result (13/12)."""
    c = SimpleNamespace(ref="RIC-9", nome="prova", dsr=0.97, metriche={
        "oos": {"cagr_pct": "7.5", "sharpe": "0.75"}, "oos_parametri": {"cagr_pct": "12.5", "sharpe": "1.25"}})
    line = rapporto.riga(1, c)
    assert "+7,5%/anno" in line and "Sharpe 0,75" in line and "12,5" not in line
