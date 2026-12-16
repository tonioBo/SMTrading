"""Numbers, money, percentages and dates spoken in Italian (the podcast's script)."""

from datetime import date
from decimal import Decimal

import pytest

from smtrading.podcast import parole


@pytest.mark.parametrize(("n", "text"), [
    (0, "zero"), (1, "uno"), (8, "otto"), (11, "undici"), (17, "diciassette"), (20, "venti"),
    (21, "ventuno"), (23, "ventitré"), (28, "ventotto"), (33, "trentatré"), (40, "quaranta"),
    (99, "novantanove"), (100, "cento"), (101, "centouno"), (108, "centootto"), (180, "centottanta"),
    (200, "duecento"), (564, "cinquecentosessantaquattro"), (1000, "mille"), (1001, "mille uno"),
    (2000, "duemila"), (2023, "duemila ventitré"), (12_345, "dodicimila trecentoquarantacinque"),
    (1_000_000, "un milione"), (3_200_000, "tre milioni duecentomila"),
])
def test_intero(n, text):
    assert parole.intero(n) == text


@pytest.mark.parametrize(("v", "text"), [
    ("1.6", "più uno virgola sei per cento"), ("-0.42", "meno zero virgola quarantadue per cento"),
    ("2.345", "più due virgola tre per cento"), ("0.05", "più zero virgola zero cinque per cento"),
    ("0", "zero per cento"), ("-12", "meno dodici per cento"), ("0.004", "zero per cento"),
])
def test_percentuale(v, text):
    assert parole.percentuale(Decimal(v)) == text


def test_percentuale_senza_segno():
    assert parole.percentuale(Decimal("-1.6"), segno=False) == "uno virgola sei per cento"


@pytest.mark.parametrize(("v", "ccy", "text"), [
    ("1", "EUR", "un euro"), ("12.40", "EUR", "dodici euro e quaranta"), ("0.35", "EUR", "trentacinque centesimi di euro"),
    ("1234.56", "EUR", "mille duecentotrentacinque euro"), ("564.55", "USD", "cinquecentosessantacinque dollari"),
    ("1", "USD", "un dollaro"), ("2.05", "USD", "due dollari e cinque"), ("-3.5", "EUR", "tre euro e cinquanta"),
    ("0", "EUR", "zero euro"), ("7", "GBP", "sette sterline"), ("7", "CHF", "sette franchi svizzeri"),
])
def test_soldi(v, ccy, text):
    assert parole.soldi(Decimal(v), ccy) == text


def test_quantita():
    assert parole.quantita(Decimal(1)) == "un'azione"
    assert parole.quantita(Decimal(10)) == "dieci azioni"
    assert parole.quantita(Decimal("0.035")) == "una frazione di azione"
    assert parole.quantita(Decimal("2.5")) == "circa tre azioni"


def test_data():
    assert parole.data_parlata(date(2026, 12, 9)) == "mercoledì nove dicembre"
    assert parole.data_parlata(date(2026, 12, 1)) == "martedì primo dicembre"


@pytest.mark.parametrize(("name", "symbol", "text"), [
    ("Motorola Solutions, Inc.", "MSI", "Motorola Solutions"),
    ("Enel S.p.A.", "ENEL.MI", "Enel"),
    ("Apple Inc. Common Stock", "AAPL", "Apple"),
    ("NVIDIA Corporation", "NVDA", "NVIDIA"),
    ("Alphabet Inc. Class A", "GOOGL", "Alphabet"),
    (None, "ENEL.MI", "Enel"),
    (None, "MSI", "M S I"),
    ("", "UBER", "Uber"),
])
def test_nome_titolo(name, symbol, text):
    assert parole.nome_titolo(symbol, name) == text


def test_digits_removed_from_free_text():
    assert parole.ha_cifre("cresce del 3%") and not parole.ha_cifre("cresce molto")


def test_name_without_a_dangling_ampersand():
    assert parole.nome_titolo("JPM", "JPMorgan Chase & Co.") == "JPMorgan Chase"


# -- the codes spelled out for the voice (E16: «PANW», «REA» read wrong by every voice) --------------------------


@pytest.mark.parametrize(("text", "spoken"), [
    ("Ingresso PANW su REA", "Ingresso Palo Alto Networks sul conto reale USA"),
    ("Uscita da RIT per MCK.", "Uscita dal conto reale Europa per McKesson."),
    ("Stop di REA alzato", "Stop del conto reale USA alzato"),
    ("REA chiude in pari", "Il conto reale USA chiude in pari"),
    ("Oggi REA chiude", "Oggi il conto reale USA chiude"),
    ("Per RIT nessuna operazione", "Per il conto reale Europa nessuna operazione"),
    ("Ordine su ENI.MI", "Ordine su Eni"),
    ("Gli USA e la BCE", "Gli USA e la BCE"),  # not ours: left as written
    ("PANWX e APANW", "PANWX e APANW"),  # only whole words
])
def test_sigle_per_esteso(text, spoken):
    nomi = {"PANW": "Palo Alto Networks", "MCK": "McKesson", "ENI.MI": "Eni"}
    assert parole.sigle_per_esteso(text, nomi) == spoken


def test_sigle_without_names_only_the_accounts():
    assert parole.sigle_per_esteso("Ingresso PANW su REA", {}) == "Ingresso PANW sul conto reale USA"
