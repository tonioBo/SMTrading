"""La revisione indipendente del 19/12/2026: un numero incerto non è mai copiabile e il fascicolo resta parziale."""

import io
import re
from calendar import isleap
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP
from decimal import Decimal as D

import openpyxl
import pytest
from pypdf import PdfReader
from registro_finto import OGGI, cambi, op, registro

from smtrading.commercialista import cambi as mod_cambi
from smtrading.commercialista import excel, pdf, regole, titoli
from smtrading.commercialista.cambi import Cambi
from smtrading.commercialista.dati import Commissione, Movimento
from smtrading.commercialista.motore import calcola, fine_dati
from smtrading.commercialista.riquadri import riquadri, voci_brevi

G = date
B, S, DOPO = G(2026, 3, 3), G(2026, 3, 4), G(2027, 2, 1)
VENDITA = [op(B, "AAA", "buy", 2, 10), op(S, "AAA", "sell", 1, 20)]


def fasc(ops=VENDITA, oggi=OGGI, c=None, anno=2026, **k):
    return calcola(registro(ops, **k), c or cambi(), anno, oggi)


def righe(f, modello="Redditi PF"):
    return {(r.rigo, r.colonna): r.valore for r in riquadri(f) if r.modello == modello}


def esito(f, nome):
    return next(c.esito for c in f.controlli if c.nome == nome)


def testo(f):
    return " ".join(" ".join(p.extract_text().split()) for p in PdfReader(io.BytesIO(pdf.crea(f))).pages)


testo.__test__ = False


def foglio(f, nome, valori=True):
    return openpyxl.load_workbook(io.BytesIO(excel.crea(f)), data_only=valori)[nome]


def celle(f, nome):
    return [c.value for r in foglio(f, nome).iter_rows() for c in r if c.value is not None]


def div(symbol="AAA", importo=10):
    return [Movimento("DIV", G(2026, 3, 10), symbol, D(importo), "USD")]


def niente_da_copiare(f):
    """Nessun numero delle vendite né dei titoli, in nessun modello."""
    r, p = righe(f, "730"), righe(f)
    assert {r["T11", "1"], r["T11", "2"], r["730-3 rigo 150", "2"], r["W1", "7"], r["W1", "8"], r["W1", "10"]} == {"manca"}
    assert {p["RT52", "1"], p["RT72", "1"], p["RT73 e RT74", "1"], p["RT102", "5"], p["RW1", "29 e 30"], p["RW6", "1 e 5"]} == {"manca"}


# M1
def test_a_dividend_without_its_country_is_missing_and_partial():
    f = fasc(oggi=DOPO, movimenti=div())
    assert f.parziale and any("Stato" in x and "AAA" in x for x in f.mancano)
    assert righe(f, "730")["M31", "1–4"] == "manca" and righe(f)["RM31", "8"] == "manca"
    assert {a: b for a, b, _ in voci_brevi(f)}["Imposta su dividendi ed ETF"] == "manca"


def test_dividends_stay_partial_until_the_1042s_is_compared():
    r = registro(VENDITA, movimenti=div())
    r.titoli["AAA"] = replace(r.titoli["AAA"], isin="US0000000000", stato="069", stato_nome="Stati Uniti")
    f = calcola(r, cambi(), 2026, DOPO)
    assert f.parziale and any("1042-S" in x and "confrontare" in x for x in f.mancano)
    assert righe(f, "730")["M31", "1–4"] == "H / 069 / 8 / 26"


def test_a_dividend_of_a_ucits_fund_is_not_called_none():
    f = fasc([op(B, "FUE", "buy", 1, 10)], oggi=DOPO, movimenti=div("FUE"))
    assert esito(f, "Dividendi") == "avviso" and f.parziale


@pytest.mark.parametrize("mov", [Movimento("DIV", G(2026, 3, 10), "AAA", D(9), "GBP"),
                                 Movimento("DIV", G(2026, 3, 10), "BOH", D(9), "USD")])
def test_a_dividend_that_cannot_be_counted_leaves_no_number(mov):
    f = fasc(oggi=DOPO, movimenti=[mov])
    assert f.parziale and righe(f, "730")["M31", "1–4"] == "manca"


def test_a_provisional_average_at_the_start_of_the_year_is_told():
    c = cambi()
    c.ufficiali = {(2027, 12): (D("1.25"), "finto")}
    c.bce |= {G(2027, 12, 31): D("1.25"), B: D("1.25")}
    r = registro([op(G(2026, 12, 10), "AAA", "buy", 1, 10)], versamenti=[(G(2026, 12, 1), D(1000))])
    r.prezzi["AAA"][G(2027, 12, 31)] = D(30)
    f = calcola(r, Cambi(c.bce, c.ufficiali), 2027, G(2028, 2, 1))
    assert not f.medio.provvisoria and f.parziale and any("dicembre 2026" in x for x in f.mancano)


# M2
@pytest.mark.parametrize("oggi, anno", [(G(2027, 1, 1), 2026), (G(2027, 1, 2), 2027), (G(2028, 1, 3), 2027), (G(2028, 1, 4), 2028)])
def test_the_year_starts_with_its_first_finished_working_day(oggi, anno):
    assert mod_anno(oggi) == anno


def mod_anno(oggi):
    from smtrading.commercialista.motore import ultimo_anno
    return ultimo_anno(oggi)


def test_the_new_years_day_itself_is_no_dossier_and_no_crash_after():
    with pytest.raises(ValueError, match="2027"):
        fine_dati(2027, G(2027, 1, 1))
    assert fine_dati(2027, G(2027, 1, 2)) == G(2027, 1, 1)
    assert fasc(oggi=G(2027, 1, 2), anno=2027).fine == G(2027, 1, 1)


# M3
def test_a_failed_comparison_is_never_equal():
    assert esito(fasc(), "Quantità") == "ok"
    f = fasc(oggi=DOPO, confronto="non riuscito")
    assert esito(f, "Quantità") == "no" and f.parziale and any("Quantità" in x for x in f.mancano)
    f = fasc(in_corso=["AAA"])
    assert esito(f, "Quantità") == "no" and righe(f, "730")["T11", "1"] == 16  # un ordine in corso non toglie i numeri


def test_a_comparison_before_the_last_operations_proves_nothing():
    f = fasc(quantita_il=datetime(2026, 3, 3, 16, tzinfo=UTC), quantita_broker={"AAA": D(2)})
    assert esito(f, "Quantità") == "no"


def test_different_quantities_take_the_numbers_away():
    """Anche un frazionamento che il registro non conosce si vede solo così."""
    f = fasc(oggi=DOPO, quantita_broker={"AAA": D(3)})
    niente_da_copiare(f)
    assert f.parziale and any("Quantità" in x and "AAA" in x for x in f.mancano)


# M4
def test_after_a_split_there_is_no_number_anywhere():
    f = fasc(oggi=DOPO, anomalie=[(S, "Frazionamento finto", True)])
    niente_da_copiare(f)
    assert f.parziale and "Frazionamento finto" in f.mancano
    assert not any(isinstance(x, int | float) for n in ("Vendite", "In portafoglio", "Quadro RW") for x in celle(f, n))
    t = testo(f)
    assert "16,00" not in t and "Frazionamento finto" in t


def test_a_split_after_the_period_changes_nothing():
    f = fasc(oggi=DOPO, anomalie=[(G(2027, 1, 10), "Frazionamento finto", True)])
    assert not f.parziale and righe(f, "730")["T11", "1"] == 16


def test_a_thing_to_check_that_does_not_touch_the_costs_only_leaves_it_partial():
    f = fasc(oggi=DOPO, anomalie=[(S, "Liquidazione finta", False)])
    assert f.parziale and not f.bloccato and righe(f, "730")["T11", "1"] == 16


# M5
def test_simulated_operations_are_told():
    f = fasc(simulate=2)
    assert any("simulate" in x for x in f.avvisi)


# M6 e B7
def test_the_two_open_points_of_the_review_are_questions_with_the_rule_used():
    mese, codice = regole.DOMANDE[-2:]
    assert "cambio medio" in mese.testo and "mese" in mese.regola
    assert "colonna 14" in codice.testo and "ETF USA" in codice.testo and "Codice 1" in codice.regola
    f = fasc([op(B, "FUS", "buy", 1, 10), op(S, "FUS", "sell", 1, 15)])
    r = next(x for x in riquadri(f) if (x.rigo, x.colonna) == ("W1", "14"))
    assert r.valore == "1" and "commercialista" in r.nota
    assert "colonna 14" in testo(f)


# M7
def test_a_sale_without_its_purchase_is_not_an_empty_rw():
    f = fasc([op(S, "AAA", "sell", 1, 20)])
    niente_da_copiare(f)
    assert {a: b for a, b, _ in voci_brevi(f)}["IVAFE"] == "manca"
    assert "IVAFE manca" in testo(f)
    assert righe(f, "730")["M31", "1–4"] == "manca"  # il titolo venduto potrebbe essere un ETF


def test_totals_of_a_blocked_dossier_are_missing_in_the_files_too():
    f = fasc([*VENDITA, op(S, "BBB", "sell", 1, 20, ora=17)])
    assert f.vendite and celle(f, "Vendite")[-1] == "manca"
    assert foglio(f, "Quadro RW").cell(4 + len(f.rw), 7).value == "manca"


def test_a_kind_of_security_not_known_puts_its_sale_in_no_box():
    r = registro(VENDITA)
    r.titoli["AAA"] = replace(r.titoli["AAA"], tipo=titoli.DA_CHIARIRE)
    assert righe(calcola(r, cambi(), 2026, OGGI), "730")["T11", "1"] == "manca"


def test_nothing_sold_and_nothing_held_leave_the_boxes_empty():
    r = righe(fasc([]), "730")
    assert {r["T11", "1"], r["T11", "2"], r["W1", "1 / 3 / 4 / 5 / 6"], r["W1", "7"], r["W1", "14"]} == {"vuoto"}


def test_a_cash_that_does_not_match_gives_no_balance_to_copy():
    f = fasc(cassa_broker=D(5))
    p = righe(f)
    assert esito(f, "Cassa") == "no" and {p["RW2", "7 e 8"], p["RW2", "14 e 16"], p["RW6", "1 e 5"]} == {"manca"}


def test_no_value_mixes_a_number_with_something_missing():
    casi = [fasc(), fasc(movimenti=div()), fasc([op(S, "AAA", "sell", 1, 20)]), fasc(c=Cambi({}, {})), fasc(c=cambi(fino=G(2026, 3, 2))),
            fasc(versamenti=None, movimenti=None), fasc(VENDITA, broker="eToro", versamenti=None, movimenti=None)]
    for f in casi:
        for x in riquadri(f):
            assert x.valore == "manca" or not re.search("manca|conferm", str(x.valore)), x
        assert pdf.crea(f) and excel.crea(f)


# bassi
def test_b1_a_check_that_fails_is_listed_and_is_in_the_excel():
    f = fasc(oggi=DOPO, cassa_broker=D(5))
    assert any(x.startswith("Cassa: ") for x in f.mancano)
    assert "Controllo: Cassa" in celle(f, "Quadratura") and "Controllo: Quantità" in celle(f, "Quadratura")


def test_b3_no_measure_number_that_nobody_found():
    assert all("427541" not in fonte for _, fonte in mod_cambi.MEDIE_UFFICIALI.values())


def test_b4_an_etoro_share_in_dollars_is_told():
    k = {"broker": "eToro", "versamenti": None, "movimenti": None}
    euro, misto = [op(B, "AAA", "buy", 1, 10, "EUR")], [op(B, "AAA", "buy", 1, 10, "EUR"), op(B, "BBB", "buy", 1, 10)]
    assert "nessun cambio" in testo(fasc(euro, **k))
    t = testo(fasc(misto, **k))
    assert "nessun cambio" not in t and "Cambio usato" in t and "in dollari per BBB" in t
    assert "Acquisti in dollari" in t and "Acquisti in euro 10,000 €" in t


def test_b5_a_gain_of_cents_is_not_a_loss():
    f = fasc([op(B, "AAA", "buy", 1, "20.00"), op(S, "AAA", "sell", 1, "20.25")])
    assert f.differenza == 0
    assert next(v for v in voci_brevi(f) if v[0] in ("Guadagno", "Perdita"))[:2] == ("Guadagno", "0,20 €")
    assert righe(f)["RT102", "5"] == "vuoto" and ("RT52", "1") not in {k for k, v in righe(f).items() if v == 0}


def test_b6_a_whole_leap_year_pays_exactly_the_rate():
    assert isleap(2028)
    r = registro([op(G(2027, 12, 1), "AAA", "buy", 1, 10)], versamenti=[(G(2027, 11, 30), D(1000))])
    r.prezzi["AAA"] = {G(2027, 12, 31): D(125), G(2028, 12, 31): D(125)}
    c = Cambi({G(2027, 11, 30): D("1.25"), G(2027, 12, 1): D("1.25"), G(2027, 12, 31): D("1.25"), G(2028, 12, 29): D("1.25")}, {})
    f = calcola(r, c, 2028, G(2029, 2, 1))
    assert f.rw[0].giorni == 366 and f.ivafe == D("0.2")
    assert foglio(f, "Quadro RW", False)["H4"].value.endswith("/366")


@pytest.mark.parametrize("nome, settore, tipo", [
    ("PIMCO Dynamic Income Fund", "Finanza", titoli.DA_CHIARIRE), ("BlackRock Term Trust", "Finanza", titoli.DA_CHIARIRE),
    ("Northern Trust Corporation", "Finanza", titoli.AZIONE), ("Starwood Property Trust, Inc.", "Finanza", titoli.AZIONE),
    ("Vornado Realty Trust", "Immobiliare", titoli.AZIONE)])
def test_b8_a_closed_end_fund_is_not_a_share(nome, settore, tipo):
    assert titoli.classifica("X", nome, "us_equity", settore).tipo == tipo


# i guasti che le prove non vedevano
def test_partial_for_each_reason_alone():
    assert not fasc(oggi=DOPO).parziale
    assert fasc(oggi=DOPO, commissioni=[Commissione("CAT", G(2026, 3, 9), D(1), None)]).parziale  # solo un problema
    assert fasc(oggi=DOPO, broker="eToro").parziale
    provvisoria = Cambi(cambi().bce, {(2026, 3): (D("1.25"), "finto")})
    f = fasc(oggi=DOPO, c=provvisoria)
    assert f.medio.provvisoria and not f.problemi and f.parziale


def test_a_missing_price_is_told_for_the_rw():
    r = registro(VENDITA)
    r.prezzi["AAA"] = {}
    f = calcola(r, cambi(), 2026, DOPO)
    assert f.rw_incompleto and f.parziale and any("prezzo" in x and "AAA" in x for x in f.mancano)
    assert righe(f)["RW1", "8"] == "manca"


def test_the_days_of_a_sold_lot_do_not_count_the_sale_day():
    f = fasc([op(G(2026, 3, 2), "AAA", "buy", 1, 10), op(G(2026, 3, 9), "AAA", "sell", 1, 12)])
    assert [x.giorni for x in f.rw] == [7]


def test_a_fee_in_euro_becomes_dollars_and_an_unknown_one_blocks():
    ops = [replace(VENDITA[0], fee=D(4), fee_valuta="EUR"), VENDITA[1]]
    f = fasc(ops)
    assert f.vendite[0].fee_acquisto == D("2.50") and f.vendite[0].costo == D("10.00")
    f = fasc([replace(VENDITA[0], fee=D(4), fee_valuta="GBP"), VENDITA[1]])
    assert righe(f, "730")["T11", "2"] == "manca"


def test_the_excel_formulas_compute_the_engine_numbers():
    """Le formule rifatte qui, cella per cella: non bastano i valori che scriviamo accanto."""
    f = fasc([op(B, "AAA", "buy", 3, "10.11", fee="1.5"), op(S, "AAA", "sell", 2, "20.37", fee="0.7")])
    f2 = fasc([op(B, "AAA", "buy", 3, "10.11", "EUR", fee="1.5"), op(S, "AAA", "sell", 2, "20.37", "EUR", fee="0.7")],
              broker="eToro", versamenti=None, movimenti=None)
    for x in (f, f2):
        ws = foglio(x, "Vendite", False)

        def vale(ref, ws=ws):
            v = ws[ref].value
            if not (isinstance(v, str) and v.startswith("=")):
                return v if isinstance(v, str) else D(str(v))
            e = re.sub(r'IF\((\w+)="EUR",1,(\w+)\)', lambda m: "D(1)" if vale(m[1]) == "EUR" else m[2], v[1:])
            e = re.sub(r"(?<![\w(])([A-Z]\d+)|(?<=\()([A-Z]\d+)", lambda m: f"vale('{m[1] or m[2]}')", e)
            return eval(e, {"vale": vale, "D": D, "ROUND": lambda a, n: a.quantize(D(1).scaleb(-n), ROUND_HALF_UP)})

        v = x.vendite[0]
        assert (vale("O4"), vale("P4"), vale("Q4")) == (v.incasso, v.costo, v.risultato)
        assert v.fee_vendita and v.fee_acquisto
