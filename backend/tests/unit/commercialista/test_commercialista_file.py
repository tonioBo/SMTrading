"""Blocco D: riquadri per anno, PDF ed Excel, su dati inventati."""

import io
from datetime import date
from decimal import Decimal as D

import openpyxl
import pytest
from pypdf import PdfReader
from registro_finto import OGGI, cambi, op, registro

from smtrading.commercialista import excel, pdf, regole
from smtrading.commercialista.dati import Movimento
from smtrading.commercialista.motore import calcola
from smtrading.commercialista.riquadri import riquadri

G = date
B, S = G(2026, 3, 3), G(2026, 3, 4)
GUADAGNO = [op(B, "AAA", "buy", 1, 10), op(S, "AAA", "sell", 1, 20), op(B, "BBB", "buy", 1, 10)]
TUTTO = [*GUADAGNO, op(B, "FUE", "buy", 1, 10), op(S, "FUE", "sell", 1, 20), op(B, "FUS", "buy", 1, 10), op(S, "FUS", "sell", 1, 15)]
DIVIDENDI = [Movimento("DIV", G(2026, 3, 10), "AAA", D(10), "USD"), Movimento("DIVNRA", G(2026, 3, 10), "AAA", D("-1.5"), "USD")]


def fasc(ops=GUADAGNO, oggi=OGGI, **k):
    return calcola(registro(ops, **k), cambi(), 2026, oggi)


def righe(f, modello):
    return {(r.rigo, r.colonna): r.valore for r in riquadri(f) if r.modello == modello}


def _testo(raw):
    return " ".join(" ".join(p.extract_text().split()) for p in PdfReader(io.BytesIO(raw)).pages)


def test_the_models_of_the_year_and_their_codes():
    m = regole.modello(2026)
    assert (m.anno_modello, m.da_ricontrollare) == (2026, True)  # i modelli 2027 non ci sono ancora
    assert not regole.modello(2025).da_ricontrollare
    assert (m.f24["capitale"], m.f24["azioni"], m.f24["ivafe"]) == ("1242", "1100", "4043")
    assert m.codice_deposito == "20" and len(regole.DOMANDE) == 8
    assert all(d.regola for d in regole.DOMANDE)  # ogni punto aperto dice la regola usata


def test_a_gain_in_both_models():
    r, p = righe(fasc(), "730"), righe(fasc(), "Redditi PF")
    assert (r["T11", "1"], r["T11", "2"], r["730-3 rigo 150", "2"]) == (16, 8, "vuoto")
    assert (p["RT52", "2"], p["RT72", "1"], p["RT73 e RT74", "1"], p["RT102", "5"]) == (8, 8, 2, "vuoto")
    assert r["W1", "1 / 3 / 4 / 5 / 6"] == "1 / 20 / 069 / 100 / 1" and r["W1", "14"] == "3"
    assert not any(k[0] == "T102" for k in r)  # la perdita dell'anno non va in T102


def test_a_loss_is_carried_and_has_no_tax():
    f = fasc([op(B, "AAA", "buy", 1, 20), op(S, "AAA", "sell", 1, 10)])
    assert righe(f, "730")["730-3 rigo 150", "2"] == 8
    p = righe(f, "Redditi PF")
    assert (p["RT52", "1"], p["RT72", "1"], p["RT102", "5"]) == (8, "vuoto", 8)


def test_dividends_and_etf_gains_have_their_rows():
    f = fasc(TUTTO, movimenti=DIVIDENDI)
    r, p = righe(f, "730"), righe(f, "Redditi PF")
    assert r["M31", "1–4"] == "B / 040 / 8 / 26" and r["M31 (2)", "1–4"] == "H / da confermare / 8 / 26"
    assert r["D2", "1 e 2"] == "4 / 4" and p["RL2", "1 e 2"] == "4 / 4"
    assert p["RM31", "8"] == 2 and p["RM31 (2)", "8"] == 2
    assert r["W1", "14"] == "4"


def test_the_cash_over_5000_euro_pays_the_fixed_tax():
    f = fasc(versamenti=[(G(2026, 3, 1), D(10000))])
    p = righe(f, "Redditi PF")
    assert f.ivafe_conto > 0 and p["RW2", "29 e 30"] == 3 and ("RW2", "14 e 16") not in p
    assert righe(fasc(), "Redditi PF")["RW2", "14 e 16"] == "5 e casella barrata"


def test_a_blocked_dossier_gives_no_number_to_copy():
    f = fasc([op(S, "AAA", "sell", 1, 20)])
    r = righe(f, "730")
    assert (r["T11", "1"], r["T11", "2"]) == ("manca", "manca")
    assert "senza il suo acquisto" in _testo(pdf.crea(f))


def test_the_pdf_says_it_is_partial_and_has_the_numbers():
    raw = pdf.crea(fasc())
    t = _testo(raw)
    assert len(PdfReader(io.BytesIO(raw)).pages) == 6
    for x in ("PARZIALE – dati al 31/03/2026", "16,00 €", "8,00 €", "Promemoria, non consulenza", "T11", "RT73 e RT74",
              "Da chiedere al commercialista", "Quadratura con il conto", "modelli 2027"):
        assert x in t, x
    assert "ESEMPIO" not in t


def test_a_complete_one_has_no_partial_mark():
    t = _testo(pdf.crea(fasc(oggi=G(2027, 2, 1))))
    assert "PARZIALE" not in t and "dati al 31/12/2026" in t


def test_etoro_says_it_does_not_match():
    f = fasc([op(B, "AAA", "buy", 1, 10, "EUR"), op(S, "AAA", "sell", 1, 9, "EUR")], broker="eToro", versamenti=None, movimenti=None,
             correzioni=[(G(2026, 3, 9), D(7), "correzione (Prova: 123,45 $)")])
    t = _testo(pdf.crea(f))
    assert "PARZIALE" in t and "NON QUADRATO" in t and "Estratto conto eToro" in t and "123,45 $ in tutto secondo Prova" in t


@pytest.mark.parametrize("f", [fasc(), fasc(TUTTO, movimenti=DIVIDENDI), fasc([]), fasc([op(S, "AAA", "sell", 1, 20)])])
def test_every_case_gives_both_files(f):
    assert pdf.crea(f).startswith(b"%PDF")
    wb = openpyxl.load_workbook(io.BytesIO(excel.crea(f)))
    assert wb.sheetnames[:5] == ["Leggimi", "Riquadri 730", "Riquadri Redditi PF", "Vendite", "In portafoglio"]


def test_the_excel_has_formulas_that_give_the_same_numbers():
    f = fasc()
    raw = excel.crea(f)
    formule, valori = openpyxl.load_workbook(io.BytesIO(raw)), openpyxl.load_workbook(io.BytesIO(raw), data_only=True)
    assert formule["Riquadri 730"]["D4"].value == "=ROUND(Vendite!O5,0)" and valori["Riquadri 730"]["D4"].value == 16
    assert formule["Vendite"]["O4"].value.startswith("=ROUND(E4*J4") and valori["Vendite"]["O5"].value == 16
    voci = [c.value for c in formule["Quadratura"]["A"]]
    assert "= Cassa calcolata" in voci and all(c.data_type != "f" for c in formule["Quadratura"]["A"])


def test_a_text_is_never_a_formula():
    f = fasc()
    f.registro.titoli["AAA"] = f.registro.titoli["AAA"].__class__("AAA", "=1+1", "Azione")
    ws = openpyxl.load_workbook(io.BytesIO(excel.crea(f)))["Vendite"]
    assert ws["B4"].data_type == "s"


def test_the_file_name():
    assert pdf.nome_file(fasc(), "pdf") == "fascicolo-alpaca-prova-2026-parziale.pdf"
