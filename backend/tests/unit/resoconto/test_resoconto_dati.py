from datetime import date, timedelta

import pytest
from resoconto_finto import END, START, operazione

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
