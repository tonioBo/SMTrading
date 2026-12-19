from datetime import date, timedelta
from decimal import Decimal as D

import pytest
from resoconto_finto import END, START, mese_finto, operazione

from smtrading.resoconto import dati
from smtrading.resoconto.dati import mese, migliori_peggiori


def test_the_month():
    m = mese("scorso", date(2027, 1, 1))
    assert (m.inizio, m.fine, m.parziale, m.chiave, m.nome) == (
        date(2026, 12, 1), date(2026, 12, 31), False, "2026-12", "dicembre 2026")
    assert mese("scorso", date(2028, 3, 31)).fine == date(2028, 2, 29)
    p = mese("corrente", date(2026, 12, 19))
    assert (p.inizio, p.fine, p.parziale) == (date(2026, 12, 1), date(2026, 12, 19), True)
    with pytest.raises(ValueError):
        mese("prossimo", date(2026, 12, 19))


def test_best_and_worst_only_of_the_operations_closed_in_the_month():
    prima = operazione("OLD", 2, "999") | {"closed_at": START - timedelta(seconds=1)}
    dopo = operazione("NEW", 2, "999") | {"closed_at": END}
    aperta = operazione("OPEN", 2, "999") | {"closed_at": None}
    ignota = operazione("NA", 2, "1") | {"net_pnl_eur": None}
    ops = [operazione(f"S{i}", 3, str(v)) for i, v in enumerate((5, -1, 0, 9, -7, 2, 3, 4, 1))]
    k = migliori_peggiori([prima, dopo, aperta, ignota, *ops], START, END)
    assert (k["chiuse"], k["in_guadagno"], k["in_perdita"], k["senza_valore"]) == (10, 6, 2, 1)
    assert [t["net_pnl_eur"] for t in k["migliori"]] == [9, 5, 4, 3, 2]
    assert [t["net_pnl_eur"] for t in k["peggiori"]] == [-7, -1]  # the worst first; a zero is neither


def test_what_is_missing_is_named():
    d = mese_finto()
    assert dati.mancanti(d) == []
    d["total"]["change_eur"] = None
    d["benchmarks"][0] |= {"as_of": date(2026, 11, 27)}
    d["benchmarks"][1] |= {"change_pct": None, "as_of": None}
    d["chiuse"]["senza_valore"] = 2
    assert dati.mancanti(d) == [
        "il risultato dei conti reali",
        "la chiusura di SPY del 30/11/2026", "l'indice QQQ", "il risultato di 2 operazioni chiuse"]


def test_an_exchange_closed_on_the_last_day_is_not_missing():
    d = mese_finto()
    d["benchmarks"][2] |= {"as_of": date(2026, 12, 30), "expected": date(2026, 12, 30)}
    assert dati.mancanti(d) == []


def test_accounts_without_any_value_do_not_wait_for_data_that_never_comes():
    from resoconto_finto import mese_vuoto

    d = mese_vuoto()
    for b in d["benchmarks"]:
        b |= {"change_pct": D(1), "as_of": b["expected"]}
    assert dati.mancanti(d) == []
