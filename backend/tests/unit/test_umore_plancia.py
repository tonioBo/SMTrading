"""The Plancia's social-mood summary (owner 12/12), the pure part: the titles talked about today, the alerts on the
real-money holdings first; never an alert before the title has been observed long enough (`aggregate`'s
`storico_sufficiente`, from the day SMTrading first searched it: «storico in costruzione»)."""

from datetime import date, timedelta

from smtrading.umore import aggregate, plancia


def _rows(day: date, n: int, tono: int, voce: bool = False):
    return [aggregate.Lettura(giorno=day, tono=tono, voce=voce, spam=False) for _ in range(n)]


def test_titles_today_alerts_first_and_never_without_enough_observed_days():
    today = date(2026, 12, 11)
    history = [r for d in range(1, 31) for r in _rows(today - timedelta(days=d), 2, 1)]
    rows = {
        "PGR": history + _rows(today, 12, -1),  # held, observed 30 days: spike + tone drop -> alert
        "NEW": _rows(today, 15, -2),  # held, observed since yesterday: whatever the signals, no alert
        "AAPL": _rows(today, 3, 1),  # quiet, not held, never observed before
        "MSI": history + _rows(today, 1, 0),  # held, quiet
        "OLD": _rows(today - timedelta(days=1), 4, 1),  # nothing today: left out
        # held, its first search reached 30 days back but it was first searched 3 days ago: still no baseline
        "FRESH": history + _rows(today, 12, -1),
    }
    observed = {"PGR": today - timedelta(days=30), "NEW": today - timedelta(days=1), "AAPL": None,
                "MSI": today - timedelta(days=30), "OLD": today - timedelta(days=30),
                "FRESH": today - timedelta(days=3)}
    out = plancia.titoli_oggi(rows, observed=observed, held={"PGR", "NEW", "MSI", "FRESH"}, today=today, limit=10)
    assert [t["simbolo"] for t in out] == ["PGR", "NEW", "FRESH", "MSI", "AAPL"]
    pgr = out[0]
    assert pgr["in_portafoglio"] is True and pgr["avviso"] is True and pgr["storico"] is True
    assert pgr["menzioni"] == 12 and pgr["tono_medio"] == "-1.00" and pgr["media_30g"] == "2.00"
    assert pgr["segnali"] == ["picco_menzioni", "tono_crollato"]
    for t in out[1:3]:
        assert t["avviso"] is False and t["storico"] is False and t["segnali"] == [] and t["media_30g"] is None
    assert out[2]["menzioni"] == 12
    assert out[3]["storico"] is True and out[3]["avviso"] is False
    assert out[4]["storico"] is False
    assert [t["simbolo"] for t in plancia.titoli_oggi(rows, observed=observed, held=set(), today=today,
                                                      limit=2)] == ["PGR", "NEW"]
