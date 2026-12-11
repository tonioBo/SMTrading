"""The statistics of the «banco di prova»: 95% intervals next to every score, ties within the noise, the
«consigliato» picking the fastest of the models statistically tied with the best, the blind pairwise judgement."""

import pytest

from smtrading.banco import coppie, misure, usi
from smtrading.banco.rapporto import Caso, Risultato, consigliato, pari_al_migliore, tabella

# -- intervals -------------------------------------------------------------------------------------------------------


def test_wilson_known_values():
    lo, hi = misure.wilson(8, 10)
    assert lo == pytest.approx(49.0, abs=0.1) and hi == pytest.approx(94.3, abs=0.1)
    lo, hi = misure.wilson(10, 10)  # all right: the upper bound is 100, the lower well below
    assert hi == 100.0 and lo == pytest.approx(72.2, abs=0.1)
    assert misure.wilson(0, 0) is None


def test_wilson_narrows_with_more_cases():
    small = misure.wilson(8, 10)
    big = misure.wilson(80, 100)
    assert big[1] - big[0] < small[1] - small[0]


def test_interval_of_partial_scores():
    lo, hi = misure.intervallo_punteggi([100, 50, 100, 75])  # mean 81.25 over 4 cases
    assert lo < 81.25 < hi
    assert misure.intervallo_punteggi([]) is None


def test_bootstrap_is_deterministic_and_brackets_the_statistic():
    xs = [1, 0, 1, 1, 0, 1, 1, 1, 0, 1] * 3

    def media(c):
        return 100 * sum(c) / len(c)

    a = misure.bootstrap(xs, media)
    assert a == misure.bootstrap(xs, media)
    assert a[0] < media(xs) < a[1]
    assert misure.bootstrap([], media) is None


def test_paired_difference():
    a = [100, 100, 0, 100, 100, 0, 100, 100, 100, 100]
    lo, hi = misure.differenza_appaiata(a, a)
    assert lo == hi == 0
    b = [0] * 10
    lo, hi = misure.differenza_appaiata(a, b)
    assert lo > 0  # a clearly better
    assert misure.differenza_appaiata([], []) is None


# -- ties and «consigliato» ----------------------------------------------------------------------------------------


def riga(modello, punteggi, secondi, **kw):
    r = Risultato(uso="sentiment", modello=modello,
                  casi=[Caso(f"c{i}", p, secondi, True) for i, p in enumerate(punteggi)])
    return {**r.as_dict(), **kw}


def test_as_dict_has_the_interval_and_the_outputs():
    r = Risultato(uso="podcast", modello="m", casi=[Caso("a", 100, 1.0, True, uscita="{\"frasi\": []}"),
                                                    Caso("b", 50, 1.0, True)])
    d = r.as_dict()
    lo, hi = d["intervallo_95"]
    assert lo < d["punteggio"] < hi
    assert d["dettaglio"][0]["uscita"] == "{\"frasi\": []}"
    assert "uscita" not in d["dettaglio"][1]
    assert Risultato(uso="x", modello="m", punteggio=40.0, intervallo=(30.0, 50.0)).as_dict()[
        "intervallo_95"] == [30.0, 50.0]


def test_a_small_difference_on_few_cases_is_a_tie_the_faster_wins():
    u = usi.uso("sentiment")
    best = riga("grande", [100] * 9 + [0], 5.0)  # 90
    small = riga("piccolo", [100] * 8 + [0, 0], 1.0)  # 80, one case worse
    assert pari_al_migliore(best, small)
    c = consigliato(u, [best, small])
    assert c["modello"] == "piccolo"
    assert "pari" in c["motivo"]


def test_a_clear_difference_is_not_a_tie_even_if_slower():
    u = usi.uso("sentiment")
    n = 40
    best = riga("grande", [100] * n, 5.0)
    small = riga("piccolo", [100] * (n // 2) + [0] * (n // 2), 1.0)
    assert not pari_al_migliore(best, small)
    assert consigliato(u, [best, small])["modello"] == "grande"


def test_more_than_two_points_apart_can_still_be_a_tie():
    """The old fixed 2-point rule is gone: 5 points on 20 cases is noise."""
    u = usi.uso("sentiment")
    best = riga("grande", [100] * 19 + [0], 5.0)  # 95
    small = riga("piccolo", [100] * 18 + [0, 0], 1.0)  # 90
    assert consigliato(u, [best, small])["modello"] == "piccolo"


def test_tie_without_cases_uses_the_intervals():
    a = {"modello": "a", "punteggio": 90.0, "intervallo_95": [80.0, 96.0], "dettaglio": []}
    b = {"modello": "b", "punteggio": 85.0, "intervallo_95": [75.0, 92.0], "dettaglio": []}
    c = {"modello": "c", "punteggio": 50.0, "intervallo_95": [40.0, 60.0], "dettaglio": []}
    assert pari_al_migliore(a, b)
    assert not pari_al_migliore(a, c)


def test_table_shows_the_interval():
    from datetime import UTC, datetime

    from smtrading.banco.rapporto import rapporto

    rep = rapporto([riga("m", [100, 0, 100], 1.0)], fino_a=datetime(2026, 12, 11, tzinfo=UTC), n=None)
    assert "IC95" in tabella(rep)


# -- blind pairs ------------------------------------------------------------------------------------------------------


def _rep():
    righe = []
    for m in ("a", "b", "c"):
        r = Risultato(uso="podcast", modello=m, casi=[Caso("p1", 100, 1, True, uscita=f"uscita {m} p1"),
                                                       Caso("p2", 100, 1, True, uscita=f"uscita {m} p2")])
        righe.append(r.as_dict())
    return {"usi": {"podcast": {"righe": righe}}}


def test_blind_pairs_hide_the_models():
    fogli, chiave = coppie.prepara(_rep(), "podcast", seed=1)
    assert len(fogli["coppie"]) == 6  # 3 pairs of models × 2 cases
    for p in fogli["coppie"]:
        assert set(p) >= {"id", "caso", "A", "B"}
        assert "modello" not in str({k: v for k, v in p.items() if k not in ("A", "B")})
        k = chiave[p["id"]]
        assert p["A"] == f"uscita {k['A']} {p['caso']}" and p["B"] == f"uscita {k['B']} {p['caso']}"
    assert coppie.prepara(_rep(), "podcast", seed=1) == (fogli, chiave)
    assert fogli["coppie"][0].get("ingresso")  # the podcast headlines of the case, to judge faithfulness


def test_blind_pairs_count_the_verdicts():
    fogli, chiave = coppie.prepara(_rep(), "podcast", seed=1)
    verdetti = {}
    for p in fogli["coppie"]:
        k = chiave[p["id"]]
        verdetti[p["id"]] = "A" if k["A"] == "a" else ("B" if k["B"] == "a" else "pari")
    out = coppie.conta(chiave, verdetti)
    assert out["a"]["vinte"] == 4 and out["a"]["perse"] == 0
    assert out["b"]["pari"] == 2 and out["c"]["pari"] == 2
    assert out["a"]["quota_pct"] == 100.0
    assert out["a"]["intervallo_95"][0] < 100
    with pytest.raises(ValueError):
        coppie.conta(chiave, {"x": "A"})
