"""Blocco B: LIFO, commissioni, euro, anno d'incasso, W/RW e quadrature, su dati inventati."""

from datetime import date
from decimal import Decimal as D

import pytest
from registro_finto import OGGI, cambi, op, registro

from smtrading.commercialista.dati import Commissione, Movimento
from smtrading.commercialista.motore import calcola, data_regolamento, fine_dati

G = date


def esito(f, nome):
    return next(c.esito for c in f.controlli if c.nome == nome)


def test_lifo_takes_the_last_bought_first_and_splits_the_sale():
    f = calcola(registro([op(G(2026, 3, 2), "AAA", "buy", 2, 10), op(G(2026, 3, 3), "AAA", "buy", 1, 15),
                          op(G(2026, 3, 4), "AAA", "sell", 2, 20)]), cambi(), 2026, OGGI)
    assert [(v.comprato, v.q, v.incasso, v.costo) for v in f.vendite] == [
        (G(2026, 3, 3), D(1), D("16.00"), D("12.00")), (G(2026, 3, 2), D(1), D("16.00"), D("8.00"))]
    assert (f.incasso, f.costo, f.differenza, f.imposta) == (D("32.00"), D("20.00"), 12, 3)
    assert [(a.symbol, a.q, a.costo) for a in f.aperti] == [("AAA", D(1), D("8.00"))]


def test_the_daily_fees_go_by_value_cat_on_all_reg_on_the_sells():
    g = G(2026, 3, 4)
    f = calcola(registro([op(G(2026, 3, 3), "AAA", "buy", 1, 10), op(g, "BBB", "buy", 1, 30), op(g, "AAA", "sell", 1, 10, ora=16)],
                         commissioni=[Commissione("CAT", g, D("0.40"), None), Commissione("REG", g, D("0.10"), None)]),
                cambi(), 2026, OGGI)
    assert f.vendite[0].fee_vendita == D("0.20") and f.vendite[0].fee_acquisto == 0
    assert f.aperti[0].fee == D("0.30")
    assert f.vendite[0].costo == D("8.16") and esito(f, "Cassa") == "ok"


def test_a_fee_of_one_order_and_one_without_orders():
    o = op(G(2026, 3, 3), "AAA", "buy", 1, 10)
    f = calcola(registro([o], commissioni=[Commissione("", None, D(1), o.id)]), cambi(), 2026, OGGI)
    assert f.aperti[0].fee == 1
    f = calcola(registro([o], commissioni=[Commissione("CAT", G(2026, 3, 9), D(1), None)]), cambi(), 2026, OGGI)
    assert esito(f, "Cassa") == "ok" and any("commission" in x for x in f.problemi)


def test_prices_in_euro_need_no_rate_but_their_dollar_fees_do():
    f = calcola(registro([op(G(2026, 3, 3), "AAA", "buy", 1, 10, "EUR", "1"), op(G(2026, 3, 4), "AAA", "sell", 1, 12, "EUR", "1")],
                         broker="eToro", versamenti=None, movimenti=None), cambi(), 2026, OGGI)
    assert (f.incasso, f.costo) == (D("12.00"), D("11.60"))


def test_a_sale_without_its_purchase_blocks_never_costs_zero():
    f = calcola(registro([op(G(2026, 3, 4), "AAA", "sell", 1, 20)]), cambi(), 2026, OGGI)
    assert f.bloccato and not f.vendite and f.parziale
    assert any("AAA" in x and "acquisto" in x for x in f.problemi)


def test_an_unknown_currency_or_a_missing_rate_blocks():
    assert calcola(registro([op(G(2026, 3, 3), "AAA", "buy", 1, 10, "GBP"), op(G(2026, 3, 4), "AAA", "sell", 1, 10, "GBP")]),
                   cambi(), 2026, OGGI).bloccato
    f = calcola(registro([op(G(2026, 3, 3), "AAA", "buy", 1, 10), op(G(2026, 3, 30), "AAA", "sell", 1, 10)]),
                cambi(fino=G(2026, 3, 10)), 2026, OGGI)
    assert f.bloccato and any("cambio" in x for x in f.problemi)


def test_etf_gains_leave_the_shares_box_and_their_losses_stay():
    b, s = G(2026, 3, 3), G(2026, 3, 4)
    f = calcola(registro([op(b, "FUE", "buy", 1, 10), op(s, "FUE", "sell", 1, 20), op(b, "FUS", "buy", 1, 10),
                          op(s, "FUS", "sell", 1, 15), op(b, "AAA", "buy", 1, 10), op(s, "AAA", "sell", 1, 11),
                          op(G(2026, 3, 5), "FUE", "buy", 1, 10), op(G(2026, 3, 6), "FUE", "sell", 1, 5)]), cambi(), 2026, OGGI)
    assert [v.symbol for v in f.vendite] == ["AAA", "FUE"] and (f.incasso, f.costo) == (D("12.80"), D("16.00"))
    assert [(p.symbol, p.lettera, p.stato, p.lordo_eur) for p in f.proventi] == [
        ("FUE", "B", "040", D("8.00")), ("FUS", "4", None, D("4.00"))]


def test_dividends_gross_with_the_withholding_apart():
    f = calcola(registro([op(G(2026, 3, 3), "AAA", "buy", 1, 10)], movimenti=[
        Movimento("DIV", G(2026, 3, 10), "AAA", D(10), "USD"), Movimento("DIVNRA", G(2026, 3, 10), "AAA", D("-1.5"), "USD"),
        Movimento("INT", G(2026, 3, 11), None, D(5), "USD")]), cambi(), 2026, OGGI)
    assert [(p.lettera, p.lordo, p.ritenuta, p.lordo_eur, p.imposta) for p in f.proventi] == [
        ("H", D(10), D("1.5"), D("8.00"), D("2.08")), ("G", D(5), D(0), D("4.00"), D("1.04"))]
    assert esito(f, "Cassa") == "ok" and esito(f, "Dividendi") == "avviso"


def test_the_year_is_the_one_of_the_payment():
    assert data_regolamento(G(2026, 12, 31), "USD") == G(2027, 1, 4)  # T+1, 1° gennaio e fine settimana saltati
    assert data_regolamento(G(2026, 12, 30), "EUR") == G(2027, 1, 4)  # T+2
    assert data_regolamento(G(2027, 10, 12), "EUR") == G(2027, 10, 13)  # T+1 in Europa dall'11/10/2027
    r = registro([op(G(2026, 3, 3), "AAA", "buy", 2, 10), op(G(2026, 12, 30), "AAA", "sell", 1, 20),
                  op(G(2026, 12, 31), "AAA", "sell", 1, 20)])
    f = calcola(r, cambi(), 2026, G(2027, 2, 1))
    assert [v.venduto for v in f.vendite] == [G(2026, 12, 30)]
    assert any("2027" in x and "AAA" in x for x in f.avvisi)
    f = calcola(r, cambi(), 2027, G(2027, 2, 1))
    assert [v.venduto for v in f.vendite] == [G(2026, 12, 31)]


def test_rw_by_lot_days_and_ivafe():
    f = calcola(registro([op(G(2026, 3, 2), "AAA", "buy", 1, 10), op(G(2026, 3, 2), "BBB", "buy", 1, 10),
                          op(G(2026, 3, 2), "AAA", "sell", 1, 12, ora=16)]), cambi(), 2026, OGGI)
    assert f.fine == G(2026, 3, 31)
    assert [(x.symbol, x.giorni, x.iniziale, x.finale) for x in f.rw] == [
        ("AAA", 1, D("8.00"), D("9.60")), ("BBB", 30, D("8.00"), D("16.00"))]
    assert f.ivafe == sum(x.finale * D("0.002") * x.giorni / 365 for x in f.rw)
    assert f.cassa.massimo == 1000 and f.cassa.giorni == 31


def test_a_lot_of_the_year_before_starts_on_the_first_of_january():
    f = calcola(registro([op(G(2025, 12, 10), "AAA", "buy", 1, 10)], versamenti=[(G(2025, 12, 1), D(1000))]),
                cambi(), 2026, OGGI)
    x = f.rw[0]
    assert (x.dal, x.iniziale, x.giorni) == (G(2026, 1, 1), D("12.00"), 90)  # prezzo del 31/12 prima
    assert (f.cassa.dal, f.cassa.iniziale) == (G(2026, 1, 1), D(990))


def test_the_cash_not_matching_by_a_cent_is_told():
    r = registro([op(G(2026, 3, 3), "AAA", "buy", "0.333", "10.01")])
    assert esito(calcola(r, cambi(), 2026, OGGI), "Cassa") == "ok"
    r.cassa_broker += D("0.01")
    f = calcola(r, cambi(), 2026, OGGI)
    assert esito(f, "Cassa") == "no" and f.parziale


def test_the_quantities_and_the_anomalies():
    r = registro([op(G(2026, 3, 3), "AAA", "buy", 2, 10)], quantita_broker={"AAA": D(1)}, anomalie=[(G(2026, 3, 4), "frazionamento finto", True)])
    f = calcola(r, cambi(), 2026, OGGI)
    assert esito(f, "Quantità") == "no" and "frazionamento finto" in f.problemi


def test_etoro_is_partial_and_lists_what_is_missing():
    f = calcola(registro([op(G(2026, 3, 3), "AAA", "buy", 1, 10, "EUR")], broker="eToro", versamenti=None, movimenti=None,
                         correzioni=[(G(2026, 3, 9), D(7), "nota finta")]), cambi(), 2026, OGGI)
    assert f.parziale and esito(f, "Cassa") == "no"
    assert any("Estratto conto eToro" in x for x in f.mancano) and f.cassa is None
    assert any("09/03/2026" in x and "non" in x for x in f.avvisi)  # la correzione tecnica: segnalata, non contata


def test_a_closed_year_that_matches_is_complete():
    ops = [op(G(2026, 3, 3), "AAA", "buy", 1, 10), op(G(2026, 3, 4), "AAA", "sell", 1, 20)]
    f = calcola(registro(ops), cambi(), 2026, G(2027, 2, 1))
    assert f.fine == G(2026, 12, 31) and not f.parziale
    assert calcola(registro(ops), cambi(), 2026, OGGI).parziale  # l'anno non è finito


@pytest.mark.parametrize("oggi, fine", [(G(2026, 4, 4), G(2026, 4, 3)), (G(2026, 4, 5), G(2026, 4, 3)), (G(2027, 1, 1), G(2026, 12, 31))])
def test_the_data_end_on_the_last_working_day_before_today(oggi, fine):
    assert fine_dati(2026, oggi) == fine


def test_an_account_without_operations():
    f = calcola(registro([]), cambi(), 2026, OGGI)
    assert (f.incasso, f.imposta, f.ivafe, f.rw) == (0, 0, 0, [])
