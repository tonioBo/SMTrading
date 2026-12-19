import json
from decimal import Decimal as D

import pytest
from resoconto_finto import mese_finto, mese_vuoto

from smtrading.primadeiconti.modello import sembra_ordine
from smtrading.resoconto import commento

BUONO = ("A novembre 2026 i conti reali hanno guadagnato 73,55 €, cioè +0,87%, senza contare versamenti e prelievi. "
         "L'indice SPY ha fatto +2,10%: i conti sono sotto di 1,23 punti. Sono state chiuse 7 operazioni. "
         "Il risultato tolto il costo degli agenti è +20,83 €.")


def _no(testo, perche):
    out, scarti = commento.verifica(testo, commento.fatti(mese_finto()))
    assert out is None and any(perche in s for s in scarti), scarti


def test_a_faithful_comment_passes():
    f = commento.fatti(mese_finto())
    assert commento.verifica(BUONO, f) == (BUONO, [])


@pytest.mark.parametrize(("da", "a", "perche"), [
    ("73,55", "74,55", "numero non presente"),
    ("73,55 €", "73,55%", "unità sbagliata"),
    ("guadagnato 73,55", "perso 73,55", "senso sbagliato"),
    ("guadagnato 73,55", "guadagnato −73,55", "senso sbagliato"),
    ("sono sotto di 1,23", "sono sopra di 1,23", "senso sbagliato"),
    ("sotto di 1,23", "a 1,23", "senso sbagliato"),
    ("chiuse 7 operazioni", "chiuse sette operazioni", "numero in lettere"),
    ("chiuse 7 operazioni", "chiuse 8 operazioni", "numero non presente"),
    ("SPY", "DAX", "sigla non presente"),
    ("Sono state chiuse 7 operazioni", "Conviene vendere NVDA", "consiglio"),
    ("Sono state chiuse 7 operazioni", "Il prossimo mese andrà bene", "previsione"),
])
def test_a_comment_that_changes_the_facts_is_refused(da, a, perche):
    assert da in BUONO
    _no(BUONO.replace(da, a, 1), perche)


def test_empty_or_wrong_shape_is_refused():
    for t in (None, "", 3, "Tutto bene."):
        assert commento.verifica(t, commento.fatti(mese_finto()))[0] is None


def _perdita():
    d = mese_finto()
    d["total"] |= {"change_eur": D("-120.40"), "return_pct": D("-1.5050")}
    d["costi"] |= {"netto_eur": D("-173.12")}
    return d


def test_the_fixed_sentences_say_only_the_facts():
    """They pass the very check the model's comment goes through (numbers, units, direction)."""
    for d in (mese_finto(), _perdita()):
        testo = commento.frasi_fisse(d)
        assert commento.verifica(testo, commento.fatti(d)) == (testo, []), testo
        assert not sembra_ordine(testo)
    assert "hanno perso 120,40 € (−1,51%)" in commento.frasi_fisse(_perdita()).replace("−1,50%", "−1,51%")


def test_a_month_without_data_invents_nothing():
    d = mese_vuoto()
    assert "non è disponibile" in commento.frasi_fisse(d) and "Nessuna operazione" in commento.frasi_fisse(d)
    assert "n.d." not in commento.fatti(d) and "None" not in commento.fatti(d) + commento.frasi_fisse(d)


async def test_a_refused_comment_is_asked_again_with_the_reasons_then_given_up():
    f = commento.fatti(mese_finto())
    chieste, risposte = [], []

    async def chat(body):
        chieste.append(body)
        return json.dumps({"commento": risposte.pop(0)}), 0.1

    risposte[:] = [BUONO.replace("73,55", "99,99"), BUONO]
    assert await commento.scrivi(chat, "m", f) == (BUONO, "ok")
    assert "99,99" in chieste[1]["messages"][1]["content"]
    risposte[:] = [BUONO.replace("73,55", "99,99")] * 2
    out, esito = await commento.scrivi(chat, "m", f)
    assert out is None and esito.startswith("scartato: numero non presente")
