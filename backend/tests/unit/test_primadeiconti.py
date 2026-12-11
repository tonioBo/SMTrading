"""The «prima dei conti» card (use n. 7 of the 16 GB card): the pure parts — the day-before window, the report's hour,
the surprise and distance figures, the model's numbers checked against the facts, order-like sentences refused, the
Telegram text and the hook to the company documents (use n. 6)."""

import json
import sys
import types
from datetime import date
from decimal import Decimal as D

import pytest

from smtrading.primadeiconti import documenti, fatti, modello
from smtrading.telegram.render import utf16_len

# --- the window --------------------------------------------------------------------------------------------------

def test_window_is_the_next_weekday():
    assert fatti.finestra(date(2026, 12, 10)) == (date(2026, 12, 11), date(2026, 12, 11))  # Thu -> Fri
    assert fatti.finestra(date(2026, 12, 11)) == (date(2026, 12, 12), date(2026, 12, 14))  # Fri -> Sat..Mon


def test_hour_of_the_report():
    assert fatti.ora_conti("bmo") == "prima dell'apertura"
    assert fatti.ora_conti("amc") == "dopo la chiusura"
    assert fatti.ora_conti("dmh") == "durante la seduta"
    assert fatti.ora_conti(None) is None and fatti.ora_conti("xyz") is None


# --- the figures -------------------------------------------------------------------------------------------------

def test_surprise_pct():
    assert fatti.sorpresa_pct(D("1.60"), D("1.64")) == D("2.5")
    assert fatti.sorpresa_pct(D("-0.20"), D("-0.10")) == D("50.0")  # a smaller loss is a positive surprise
    assert fatti.sorpresa_pct(D(0), D("0.10")) is None


def test_distance_pct():
    assert fatti.distanza_pct(D(180), D(200)) == D("-10.0")
    assert fatti.distanza_pct(D(230), D(200)) == D("15.0")
    assert fatti.distanza_pct(D(230), None) is None


def test_levels_from_protective_orders():
    stop = types.SimpleNamespace(role="stop_loss", type="stop", stop_price=D(180), limit_price=None)
    tp = types.SimpleNamespace(role="take_profit", type="limit", stop_price=None, limit_price=D(230))
    assert fatti.livelli([stop, tp]) == (D(180), D(230))
    # no roles: a stop-type order is the stop, a limit one the target; the tightest is kept
    s1 = types.SimpleNamespace(role=None, type="stop", stop_price=D(170), limit_price=None)
    s2 = types.SimpleNamespace(role=None, type="trailing_stop", stop_price=D(185), limit_price=None)
    assert fatti.livelli([s1, s2], lungo=True) == (D(185), None)
    assert fatti.livelli([]) == (None, None)


def test_amount_in_words_of_scale():
    assert fatti.importo(D(94500000000)) == "94,5 miliardi"
    assert fatti.importo(D(812300000)) == "812,3 milioni"
    assert fatti.importo(D("1.52")) == "1,52"


# --- the model's numbers ------------------------------------------------------------------------------------------

def test_numbers_normalized():
    assert modello.numeri("EPS 1,52 contro 1.60 (+2,5%), 11/12/2026") == {"1.52", "1.6", "2.5", "11", "12", "2026"}


def test_check_drops_fields_with_numbers_not_in_the_facts():
    allowed = modello.numeri("consenso EPS 1,52; stop 180 (-8,1%)")
    sintesi = {"notizie": "Le notizie parlano di un EPS atteso a 1,52.",
               "documenti": "Il fatturato è cresciuto del 12%.",
               "rischi": ["Lo stop è a 180, l'8,1% sotto il prezzo.", "Un calo del 20% è possibile."]}
    out, scarti = modello.verifica(sintesi, allowed)
    assert out == {"notizie": "Le notizie parlano di un EPS atteso a 1,52.", "documenti": None,
                   "rischi": ["Lo stop è a 180, l'8,1% sotto il prezzo."]}
    assert len(scarti) == 2 and all("numero" in s for s in scarti)


def test_check_drops_order_like_sentences():
    out, scarti = modello.verifica({"notizie": "Conviene vendere prima dei conti.", "documenti": "",
                                    "rischi": ["Compra se scende.", "La guidance potrebbe deludere."]}, set())
    assert out == {"notizie": None, "documenti": None, "rischi": ["La guidance potrebbe deludere."]}
    assert sum("ordine" in s for s in scarti) == 2


def test_check_rejects_a_bad_shape():
    out, scarti = modello.verifica("not a dict", set())
    assert out is None and scarti


def test_body_carries_the_facts_and_the_schema():
    body = modello.body("qwen3-14b", "FATTI: EPS 1,52", ["notizie: numero 12 non nei fatti"])
    assert body["model"] == "qwen3-14b"
    assert body["response_format"]["type"] == "json_schema"
    user = body["messages"][-1]["content"]
    assert "FATTI: EPS 1,52" in user and "numero 12 non nei fatti" in user
    assert "non dare" in body["messages"][0]["content"].lower()


async def test_summarize_retries_once_then_gives_up():
    answers = [json.dumps({"notizie": "Ricavi a 99 miliardi.", "documenti": "", "rischi": []}),
               json.dumps({"notizie": "Le notizie sono contrastanti.", "documenti": "", "rischi": ["Guidance debole."]})]
    calls = []

    async def chat(body):
        calls.append(body)
        return answers.pop(0), 0.5

    sintesi, esito = await modello.sintetizza(chat, "m", "FATTI: EPS 1,52")
    assert sintesi == {"notizie": "Le notizie sono contrastanti.", "documenti": None, "rischi": ["Guidance debole."]}
    assert esito == "ok" and len(calls) == 2

    async def bad(body):
        return "non è json", 0.1

    sintesi, esito = await modello.sintetizza(bad, "m", "FATTI")
    assert sintesi is None and esito.startswith("scartata")


# --- the text ----------------------------------------------------------------------------------------------------

def scheda(**kw):
    base = {
        "symbol": "AAPL", "nome": "Apple Inc.", "data_conti": "2026-12-12", "ora": "dopo la chiusura",
        "consenso": {"eps_stimato": "1.52", "ricavi_stimati": "94500000000"},
        "sorprese": [{"data": "2026-10-30", "eps_stimato": "1.60", "eps_effettivo": "1.64", "sorpresa_pct": "2.5"}],
        "notizie": [{"titolo": "Apple faces EU probe", "data": "2026-12-10", "tipo": "regolatorio",
                     "direzione": "negativa", "grave": True, "motivo": "indagine", "link": None}],
        "documenti": [{"titolo": "10-Q", "data": "2026-11-01", "tipo": "10-Q", "sintesi": None, "link": None}],
        "posizioni": [{"portfolio_id": "p1", "portafoglio": "REA", "qty": "10", "prezzo_medio": "190",
                       "prezzo": "200", "risultato_pct": "5.3", "stop": "180", "distanza_stop_pct": "-10.0",
                       "obiettivo": "230", "distanza_obiettivo_pct": "15.0"}],
        "osservazione": [{"portfolio_id": "p2", "portafoglio": "RIT", "motivo": "ordine d'ingresso aperto"}],
        "sintesi": {"notizie": "Indagine UE in corso.", "documenti": None, "rischi": ["Guidance debole."]},
        "sintesi_esito": "ok", "modello": "qwen3-14b",
    }
    base.update(kw)
    return base


def test_text_has_the_facts_and_the_footer():
    t = modello.testo(scheda())
    assert t.startswith("📅 PRIMA DEI CONTI · AAPL · sabato 12/12, dopo la chiusura")
    assert "REA · 10 AAPL" in t and "stop 180 (-10,0%)" in t and "obiettivo 230 (+15,0%)" in t
    assert "RIT · ordine d'ingresso aperto" in t
    assert "EPS 1,52" in t and "94,5 miliardi" in t and "+2,5%" in t
    assert "Indagine UE in corso." in t and "• Guidance debole." in t
    assert t.rstrip().endswith("Informazione, non un ordine.")


def test_model_facts_carry_no_portfolio_data():
    # owner decision 11/12: one card per symbol, read by every agent; the model never sees a portfolio's position,
    # stop, target or entry order, so its text cannot carry another portfolio's stop distance
    facts = modello.fatti_testo(scheda(liste=[{"lista": "Tech"}]))
    for forbidden in ("REA", "RIT", "Tech", "180", "230", "-10", "15,0", "stop", "obiettivo", "In posizione",
                      "In osservazione", "lista"):
        assert forbidden not in facts, forbidden
    assert "EPS 1,52" in facts and "Apple faces EU probe" in facts
    assert not {"180", "230"} & modello.numeri(facts)


def test_text_lists_the_watchlists():
    t = modello.testo(scheda(posizioni=[], osservazione=[], liste=[{"lista": "Tech"}, {"lista": "Tech"},
                                                                   {"lista": "Growth"}]))
    assert "In lista d'osservazione: Tech, Growth" in t and "stop" not in t


def test_text_without_summary_says_why_and_stays_short():
    long_news = [{"titolo": "x" * 400, "data": "2026-12-10", "tipo": None, "direzione": None, "grave": False,
                  "motivo": None, "link": None}] * 30
    t = modello.testo(scheda(sintesi=None, sintesi_esito="modello non raggiungibile", notizie=long_news))
    assert "Sintesi del modello non disponibile: modello non raggiungibile" in t
    assert utf16_len(t) <= modello.TESTO_MAX


# --- the hook to use n. 6 ----------------------------------------------------------------------------------------

async def test_documents_hook_absent_gives_empty(monkeypatch):
    monkeypatch.setattr(documenti, "AGGANCIO", "smtrading.non_esiste.schede:schede_recenti")
    assert await documenti.documenti_recenti(None, "AAPL", giorni=30) == []


async def test_documents_hook_present_and_broken(monkeypatch):
    mod = types.ModuleType("fake_documenti_uso6")

    async def schede_recenti(session, symbol, *, giorni):
        return [{"titolo": f"8-K {symbol}", "data": "2026-12-01", "tipo": "8-K", "sintesi": "cambio CFO",
                 "link": "https://example.test"}, "not a dict"]

    mod.schede_recenti = schede_recenti
    monkeypatch.setitem(sys.modules, "fake_documenti_uso6", mod)
    monkeypatch.setattr(documenti, "AGGANCIO", "fake_documenti_uso6:schede_recenti")
    out = await documenti.documenti_recenti(None, "AAPL", giorni=30)
    assert out == [{"titolo": "8-K AAPL", "data": "2026-12-01", "tipo": "8-K", "sintesi": "cambio CFO",
                    "link": "https://example.test"}]

    async def rotta(session, symbol, *, giorni):
        raise RuntimeError("boom")

    mod.schede_recenti = rotta
    assert await documenti.documenti_recenti(None, "AAPL", giorni=30) == []


@pytest.mark.parametrize("frase", ["Meglio chiudere la posizione.", "Suggerisco di alleggerire.",
                                   "Acquistare sul ribasso.", "Vendi tutto."])
def test_order_words(frase):
    assert modello.sembra_ordine(frase)


def test_not_order_words():
    assert not modello.sembra_ordine("Le vendite dell'iPhone potrebbero calare.")
