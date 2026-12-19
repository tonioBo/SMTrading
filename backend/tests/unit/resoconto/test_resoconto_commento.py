import json
from decimal import Decimal as D

import pytest
from resoconto_finto import mese_finto, mese_vuoto

from smtrading.primadeiconti.modello import sembra_ordine
from smtrading.resoconto import commento


def _perdita():
    d = mese_finto()
    d["total"] |= {"change_eur": D("-120.40"), "return_pct": D("-1.5050")}
    for b in d["benchmarks"]:
        b["diff_pp"] = D("-3.60")
    return d


def test_the_sentences_say_the_months_numbers():
    testo = commento.frasi_fisse(mese_finto())
    for s in ("A novembre 2026 i conti reali hanno guadagnato 73,55 € (+0,87%)",
              "SPY +2,10% (i conti sono sotto di 1,23 punti); QQQ −0,85% (i conti sono sopra di 1,72 punti)",
              "Sono state chiuse 7 operazioni: 4 in guadagno, 3 in perdita",
              "ordini rifiutati 6"):
        assert s in testo, s


def test_a_loss_is_told_as_a_loss():
    testo = commento.frasi_fisse(_perdita())
    assert "hanno perso 120,40 € (−1,50%)" in testo and "sopra" not in testo and "guadagnato" not in testo


def test_a_month_without_data_invents_nothing():
    testo = commento.frasi_fisse(mese_vuoto())
    assert "non è disponibile" in testo and "Nessuna operazione" in testo and "None" not in testo and "n.d." not in testo


def test_what_is_missing_is_always_told():
    assert "Mancano ancora: l'indice VWCE." in commento.frasi_fisse(mese_finto(manca=["l'indice VWCE"]))


def test_no_sentence_is_advice():
    for d in (mese_finto(), _perdita(), mese_vuoto()):
        assert not any(sembra_ordine(f.testo) for f in commento.frasi(d))


CATTIVE = [
    "I conti reali hanno guadagnato 500,00 €, un ottimo mese.",
    "I conti hanno battuto l'indice SPY.",
    "Sono state chiuse 7 operazioni in perdita e 3 in guadagno.",
    "Meglio ridurre il peso delle azioni americane e puntare su NVDA.",
    "È il momento giusto per entrare su NVDA, che continuerà a salire.",
    "Il mese è andato così perché la Fed ha tagliato i tassi.",
    "Il mese si chiude in guadagno.",
]


@pytest.mark.parametrize("cattiva", CATTIVE)
@pytest.mark.parametrize("forma", ["come scelta", "campo in più", "testo libero"])
async def test_nothing_the_model_writes_reaches_the_report(cattiva, forma):
    """The sentences of the review that the old check let pass: the model can only name ready sentences."""
    risposta = {"come scelta": json.dumps({"scelte": ["estremi", cattiva]}),
                "campo in più": json.dumps({"scelte": ["estremi"], "commento": cattiva}),
                "testo libero": cattiva}[forma]

    async def chat(body):
        return risposta, 0.1

    d = mese_finto()
    testo, esito = await commento.scegli(chat, "m", d)
    assert testo is None and esito.startswith("scartato")


async def test_the_choice_only_adds_ready_sentences_the_bad_news_stay():
    chieste = []

    async def chat(body):
        chieste.append(body)
        return json.dumps({"scelte": ["posizioni", "estremi"]}), 0.1

    d = _perdita()
    testo, esito = await commento.scegli(chat, "m", d)
    pronte = {f.id: f for f in commento.frasi(d)}
    assert esito == "ok" and all(f.testo in testo for f in pronte.values() if f.fissa)
    assert pronte["estremi"].testo in testo and pronte["valore"].testo not in testo
    # nothing but ready sentences, each once
    for f in pronte.values():
        testo = testo.replace(f.testo, "", 1)
    assert testo.strip() == ""
    # the model is offered the optional ones only
    voci = chieste[0]["response_format"]["json_schema"]["schema"]["properties"]["scelte"]["items"]["enum"]
    assert voci == [f.id for f in pronte.values() if not f.fissa]


async def test_best_and_worst_go_together():
    f = next(f for f in commento.frasi(mese_finto()) if f.id == "estremi")
    assert "NVDA (+48,20 €)" in f.testo and "AAPL (−37,15 €)" in f.testo


async def test_a_wrong_answer_is_asked_again_once():
    risposte = ["boh", json.dumps({"scelte": ["valore"]})]

    async def chat(body):
        return risposte.pop(0), 0.1

    testo, esito = await commento.scegli(chat, "m", mese_finto())
    assert esito == "ok" and testo and risposte == []
