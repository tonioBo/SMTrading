"""The Plancia's social-mood summary (owner 12/12), the pure part: the titles talked about today, the alerts on the
real-money holdings first; never an alert against an empty baseline («storico in costruzione»)."""

from datetime import date, timedelta

from smtrading.umore import aggregate, plancia


def _rows(day: date, n: int, tono: int, voce: bool = False):
    return [aggregate.Lettura(giorno=day, tono=tono, voce=voce, spam=False) for _ in range(n)]


def test_titles_today_alerts_first_and_never_on_an_empty_baseline():
    today = date(2026, 12, 11)
    history = [r for d in range(1, 31) for r in _rows(today - timedelta(days=d), 2, 1)]
    rows = {
        "PGR": history + _rows(today, 12, -1),  # held, with history: spike + tone drop -> alert
        "NEW": _rows(today, 15, -2),  # held, no history: whatever the signals, no alert
        "AAPL": _rows(today, 3, 1),  # quiet, not held
        "MSI": history + _rows(today, 1, 0),  # held, quiet
        "OLD": _rows(today - timedelta(days=1), 4, 1),  # nothing today: left out
    }
    out = plancia.titoli_oggi(rows, held={"PGR", "NEW", "MSI"}, today=today, limit=10)
    assert [t["simbolo"] for t in out] == ["PGR", "NEW", "MSI", "AAPL"]
    pgr = out[0]
    assert pgr["in_portafoglio"] is True and pgr["avviso"] is True and pgr["storico"] is True
    assert pgr["menzioni"] == 12 and pgr["tono_medio"] == "-1.00" and pgr["media_30g"] == "2.00"
    assert pgr["segnali"] == ["picco_menzioni", "tono_crollato"]
    new = out[1]
    assert new["avviso"] is False and new["storico"] is False and new["segnali"] == []
    assert out[3]["storico"] is False
    assert [t["simbolo"] for t in plancia.titoli_oggi(rows, held=set(), today=today, limit=2)] == ["PGR", "NEW"]
