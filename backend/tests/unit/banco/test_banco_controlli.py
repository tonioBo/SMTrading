"""The deterministic checks of the «banco di prova» (smtrading.banco.controlli): each returns the same answer for the
same input, no model involved."""

import pytest

from smtrading.banco import controlli as c


def test_leggi_json_takes_the_object_also_inside_fences_or_text():
    assert c.leggi_json('{"a": 1}') == {"a": 1}
    assert c.leggi_json('```json\n{"a": 2}\n```') == {"a": 2}
    assert c.leggi_json('Ecco: {"a": 3} fine') == {"a": 3}
    assert c.leggi_json("non è json") is None
    assert c.leggi_json("[1, 2]") is None


def test_numbers_in_both_notations_and_invented_ones():
    ingresso = "Ricavi a 12.4 miliardi (+3,5%), 1.250 dipendenti, utile 2,1 mln"
    assert c.numeri_inventati("Ricavi 12,4 miliardi, crescita del 3.5%", ingresso) == []
    assert c.numeri_inventati("1250 dipendenti", ingresso) == []
    assert c.numeri_inventati("utile salito a 7,3 milioni", ingresso) == ["7,3"]
    assert c.numeri_inventati("nessun numero", ingresso) == []


def test_foreign_tickers():
    universo = {"AAPL", "MSFT", "ENI.MI", "NVDA"}
    assert c.ticker_estranei("Apple (AAPL) sale, BCE ferma", ["AAPL"], {"AAPL"}, universo) == []
    assert c.ticker_estranei("AAPL e MSFT in rialzo", ["AAPL"], {"AAPL"}, universo) == ["MSFT"]
    assert c.ticker_estranei("testo", ["AAPL", "TSLA"], {"AAPL"}, universo) == ["TSLA"]


def test_italian_or_not():
    assert c.italiano("Il titolo è salito dopo i conti del trimestre, che sono stati migliori delle attese.")
    assert not c.italiano("The stock rose after the quarterly results, which were better than expected.")
    assert not c.italiano("")


@pytest.mark.parametrize(("atteso", "ottenuto", "ok"), [
    (1.37, "1,37", True), (1.37, 1.38, False), (500, "500 milioni", True), ("vendita", "Vendita ", True),
    ("Société Générale", "societe generale", True), (None, None, True), (None, "n.d.", True), (None, 3, False),
    ("2027-01-15", "2027-01-15", True), (True, True, True), (True, False, False), (12.4, 12.41, True),
])
def test_uguale(atteso, ottenuto, ok):
    assert c.uguale(atteso, ottenuto) is ok


def test_estrazione_scores_fields_and_lists():
    atteso = {"a": 1, "b": "x", "c": ["Apple", "Samsung"], "d": None}
    assert c.estrazione(atteso, {"a": 1, "b": "X", "c": ["samsung", "apple"], "d": None}) == 100.0
    assert c.estrazione(atteso, {"a": 2, "b": "x", "c": ["Apple"], "d": 5}) == pytest.approx(100 * (0 + 1 + 2 / 3 + 0) / 4)
    assert c.estrazione(atteso, None) == 0.0


def test_precision_recall_f1():
    m = c.prec_rec([(True, True), (True, False), (False, True), (False, False)])
    assert m == {"precisione": 50.0, "richiamo": 50.0, "f1": 50.0, "veri_positivi": 1, "su": 4}
    assert c.prec_rec([(False, False)])["f1"] == 100.0  # nothing to find, nothing found


def test_wer():
    assert c.wer("il prezzo è salito", "Il prezzo è salito.") == 0.0
    assert c.wer("il prezzo è salito", "il prezzo salito") == 0.25
    assert c.wer("", "") == 0.0


def test_mase_and_recall_at_k():
    assert c.mae([1, 2], [1, 4]) == 1.0
    assert c.recall_at_k(["a", "b", "c", "d"], {"c", "z"}, 3) == 0.5
    assert c.recall_at_k(["a"], set(), 3) == 1.0


def test_terms_with_alternatives():
    assert c.termini("La Fed ha tagliato i tassi", ["Fed", "tagli|ridu", "tassi"]) == 1.0
    assert c.termini("La Fed ha alzato i tassi", ["Fed", "tagli|ridu"]) == 0.5
    assert c.termini("x", []) == 1.0
