"""The local model's news: one sentence per item, each checked on its own; a refused or missing sentence leaves
that item to its template line; nothing beyond the items survives."""

import json
from datetime import date

import pytest

from smtrading.podcast import copione as cp
from smtrading.podcast import narrazione as nr
from smtrading.podcast.edizioni import USA

UBER = cp.Notizia("Arete Research Downgrades Uber Technologies to Sell", "UBER", "Uber Technologies",
                  "giudizio_analisti", "negativa", True, True)
SCHD = cp.Notizia("Suddenly, Everyone Wants To Own SCHD (Rating Upgrade)", "SCHD",
                  "Schwab U.S. Dividend Equity ETF", "giudizio_analisti", "positiva", True, False)
FED = cp.Notizia("Fed Expected to Hike Rates +25bps Today", None, None, "macro", "negativa", False, False)


def _f(*items):
    return cp.Fatti(edizione=USA, giorno=date(2026, 12, 9), notizie=list(items))


def _answer(*frasi):
    return json.dumps({"frasi": list(frasi)}, ensure_ascii=False)


def test_one_valid_sentence_per_item():
    out = nr.valida(_f(UBER, FED), _answer("Uber Technologies viene bocciata da un analista di Arete.",
                                           "Il mercato si aspetta che la Fed alzi i tassi oggi."))
    assert out == ["Uber Technologies viene bocciata da un analista di Arete.",
                   "Il mercato si aspetta che la Fed alzi i tassi oggi."]


@pytest.mark.parametrize("bad", [
    "Uber perde il 3% dopo il giudizio.", "Uber perde tre per cento dopo il giudizio.",
    "Meta ha perso una causa in Europa sulla pubblicità.",  # not the item's company
    "Uber was downgraded to sell by Arete Research today.",  # not Italian
    "**Uber** bocciata da un analista di Arete Research.", "Uber.",
])
def test_bad_sentence_falls_back(bad):
    assert nr.valida(_f(UBER), _answer(bad)) == [None]


def test_extra_sentences_dropped_and_missing_ones_none():
    assert nr.valida(_f(UBER), _answer("Uber bocciata da un analista di Arete Research.",
                                       "La Fed ha mantenuto la sua posizione sui tassi.")) == [
        "Uber bocciata da un analista di Arete Research."]
    assert nr.valida(_f(UBER, FED), _answer("Uber bocciata da un analista di Arete Research.")) == [
        "Uber bocciata da un analista di Arete Research.", None]


def test_not_json_is_refused_and_thinking_stripped():
    assert nr.valida(_f(UBER), "Uber bocciata.") is None
    assert nr.valida(_f(UBER), "<think>ok</think>" + _answer("Uber bocciata da un analista di Arete Research.")) == [
        "Uber bocciata da un analista di Arete Research."]


def test_apostrophe_fixed_and_ticker_accepted():
    out = nr.valida(_f(SCHD), _answer("Il fondo SCHD di Schwab riceve un'aggiustamento favorevole del giudizio."))
    assert out == ["Il fondo SCHD di Schwab riceve un aggiustamento favorevole del giudizio."]


def test_prompt_gives_names_and_schema_fixes_count():
    f = _f(UBER, SCHD, FED)
    body = nr._body("m", f)
    prompt = body["messages"][1]["content"]
    assert "Schwab U.S. Dividend Equity ETF" in prompt and "una sola frase" in prompt
    schema = body["response_format"]["json_schema"]["schema"]["properties"]["frasi"]
    assert schema["minItems"] == schema["maxItems"] == 3


async def test_narra_without_connector_returns_empty(monkeypatch):
    from smtrading.common.errors import ErrorCode, SMTError

    async def off(_s, _name):
        raise SMTError(ErrorCode.PROVIDER_UNAVAILABLE, "spenta")

    class _Ctx:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(nr.gateway, "prepare_source", off)
    assert await nr.narra(lambda: _Ctx(), None, _f(UBER)) == {}


# --- faithfulness (09/12 sample: «La Fed ha annunciato un aumento … previsto per oggi», «contro la banca» for a ban,
# «delle tassi») ---

META = cp.Notizia("Meta Platforms Loses EU Court Challenge to Ban on Behavioral Advertising", "META",
                  "Meta Platforms", "legale_regolatorio", "negativa", True, False)
MSI = cp.Notizia("Evercore ISI Adjusts Price Target on Motorola Solutions to $625 From $575", "MSI",
                 "Motorola Solutions", "giudizio_analisti", "positiva", False, True)
FED_DONE = cp.Notizia("Fed raises benchmark interest rates by 25 basis points, as expected", None, None, "macro",
                      "negativa", False, False)


@pytest.mark.parametrize(("title", "modal"), [
    ("Fed Expected to Hike Rates +25bps Today", True),
    ("Maserati Is Readying a Financial Turnaround Plan. It May Rely Heavily on China", True),
    ("Stablecoins had a rough 2026. Wall Street and AI agents could drive their next wave of growth", True),
    ("Bitcoin reclaims $50K as markets await Fed rate decision", True),
    ("Fed raises benchmark interest rates by 25 basis points, as expected", False),
    ("Arete Research Downgrades Uber Technologies to Sell", False),
    ("Apple beats expectations on iPhone sales", False),
])
def test_modal_headlines(title, modal):
    assert nr.modale(title) is modal


def test_modal_headline_refuses_an_assertive_sentence():
    assert nr.valida(_f(FED), _answer("La Fed ha annunciato un aumento dei tassi di interesse previsto per oggi.")) \
        == [None]
    assert nr.valida(_f(FED), _answer("La Fed alza i tassi di interesse oggi.")) == [None]  # no modality at all
    assert nr.valida(_f(FED), _answer("Oggi è atteso un rialzo dei tassi da parte della Fed.")) == [
        "Oggi è atteso un rialzo dei tassi da parte della Fed."]


def test_a_done_fact_with_as_expected_may_be_told_as_done():
    assert nr.valida(_f(FED_DONE), _answer("La Fed ha alzato i tassi di interesse, come previsto dal mercato.")) == [
        "La Fed ha alzato i tassi di interesse, come previsto dal mercato."]


def test_words_the_headline_does_not_support_are_refused():
    assert nr.valida(_f(META), _answer(
        "Meta Platforms ha perso il ricorso davanti alla Corte europea contro la banca sulla pubblicità.")) == [None]
    ok = "Meta Platforms perde il ricorso alla Corte europea contro il divieto di pubblicità comportamentale."
    assert nr.valida(_f(META), _answer(ok)) == [ok]
    bank = cp.Notizia("JPMorgan Chase Raises Dividend", "JPM", "JPMorgan Chase", "capitale_dividendi", "positiva",
                      False, False)
    assert nr.valida(_f(bank), _answer("La banca JPMorgan Chase alza il dividendo.")) == [
        "La banca JPMorgan Chase alza il dividendo."]


def test_rate_direction_must_match_the_headline():
    cut = cp.Notizia("ECB cuts rates for the third time", None, None, "macro", "positiva", False, False)
    assert nr.valida(_f(cut), _answer("La Banca centrale europea alza i tassi per la terza volta.")) == [None]
    assert nr.valida(_f(cut), _answer("La Banca centrale europea taglia i tassi per la terza volta.")) == [
        "La Banca centrale europea taglia i tassi per la terza volta."]


def test_price_target_direction_from_the_numbers():
    assert nr.variazione(MSI.titolo) == "rialzo"
    assert nr.variazione("UBS Lowers Price Target on Nike to $70 From $82") == "ribasso"
    assert nr.variazione("Arete Research Downgrades Uber Technologies to Sell") is None
    assert nr.valida(_f(MSI), _answer("Evercore abbassa il prezzo obiettivo su Motorola Solutions.")) == [None]
    ok = "Evercore alza il prezzo obiettivo su Motorola Solutions, un titolo che seguiamo."
    assert nr.valida(_f(MSI), _answer(ok)) == [ok]


def test_common_grammar_slips_are_fixed():
    out = nr.valida(_f(FED_DONE), _answer("La Fed ha alzato le tassi di interesse, delle tassi già alti."))
    assert out == ["La Fed ha alzato i tassi di interesse, dei tassi già alti."]
    lagarde = cp.Notizia("Lagarde calls digital euro 'much better' than stablecoins", None, None, "macro", "neutra",
                         False, False)
    assert nr.valida(_f(lagarde), _answer("Per la Lagarde il euro digitale è molto meglio delle stablecoin.")) == [
        "Per la Lagarde l'euro digitale è molto meglio delle stablecoin."]


def test_prompt_is_strict_with_glossary_hints_and_modality():
    body = nr._body("m", _f(META, FED, MSI))
    prompt = body["messages"][1]["content"]
    assert "divieto" in prompt  # «ban» in a headline: its glossary line is given
    assert "prezzo obiettivo" in prompt
    items = json.loads(prompt[prompt.index("Notizie:\n") + 9:])
    assert "atteso" in items[1]["modo"] and "modo" not in items[0]
    assert items[2]["variazione"] == "al rialzo"
    assert body["temperature"] <= 0.2


async def test_narra_con_merges_attempts_per_item():
    answers = iter([_answer("Uber was downgraded.", "Oggi è atteso un rialzo dei tassi da parte della Fed."),
                    _answer("Uber Technologies viene bocciata da un analista di Arete Research.", "La Fed alza i tassi."),
                    json.dumps({"fedele": [True, True]})])
    calls = []

    async def chat(body):
        calls.append(body)
        return next(answers), 1.0

    frasi, info = await nr.narra_con(chat, "m", _f(UBER, FED))
    assert frasi == ["Uber Technologies viene bocciata da un analista di Arete Research.",
                     "Oggi è atteso un rialzo dei tassi da parte della Fed."]
    assert len(calls) == 2 and len(info["raw"]) == 2  # VERIFICA off: no third call


def test_refusal_reasons_go_back_to_the_model_on_the_second_attempt():
    assert nr.scarto(UBER, "Uber perde il 3% dopo il giudizio di Arete.") == "contiene un numero"
    assert nr.scarto(FED, "La Fed alza i tassi di interesse oggi.").startswith("racconta come avvenuta")
    assert nr.scarto(META, "Meta Platforms perde il ricorso contro la banca sulla pubblicità.") \
        .startswith("usa una parola")
    body = nr._body("m", _f(UBER, FED), 1, {2: "contiene un numero"})
    prompt = body["messages"][1]["content"]
    assert "notizia 2" in prompt and "contiene un numero" in prompt


def test_first_letter_capitalised():
    assert nr.valida(_f(FED_DONE), _answer("il ceo della Fed ha alzato i tassi di interesse come previsto.")) == [
        "Il ceo della Fed ha alzato i tassi di interesse come previsto."]


async def test_narra_con_sends_the_reasons():
    answers = iter([_answer("Uber perde il 3% dopo il giudizio di Arete Research.",
                            "Oggi è atteso un rialzo dei tassi da parte della Fed."),
                    _answer("Uber Technologies viene bocciata da un analista di Arete Research.", "x"),
                    json.dumps({"fedele": [True, True]})])
    calls = []

    async def chat(body):
        calls.append(body["messages"][1]["content"])
        return next(answers), 1.0

    await nr.narra_con(chat, "m", _f(UBER, FED))
    assert "notizia 1" in calls[1] and "contiene un numero" in calls[1] and "notizia 2:" not in calls[1]


@pytest.mark.parametrize(("title", "hint"), [
    ("Tether plans to bring stablecoins deeper into DeFi", "punta a"),
    ("AF Gruppen Stock Could Be 13% Undervalued", "potrebbe"),
    ("Markets Expect A Fed Hike", "è atteso"),
    ("Market Chatter: Ferrari CEO Says Deliveries Remain Below Threshold", None),
    ("XRP Ledger catches a flaw that could have charged borrowers twice", None),
])
def test_modal_hint_by_kind(title, hint):
    got = nr.modo(title)
    assert (got is None) if hint is None else (hint in got)


def test_a_year_of_the_headline_is_spoken_in_words_any_other_number_refused():
    crm = cp.Notizia("Salesforce Reports Third-Quarter Fiscal 2027 Financial Results", "CRM", "Salesforce", "utili",
                     "neutra", False, False)
    assert nr.valida(_f(crm), _answer("Salesforce ha comunicato i risultati del terzo trimestre fiscale 2027.")) == [
        "Salesforce ha comunicato i risultati del terzo trimestre fiscale duemila ventisette."]
    assert nr.valida(_f(crm), _answer("Salesforce ha comunicato i risultati del terzo trimestre del 2026.")) == [None]


def test_failure_of_a_trial_is_not_a_bankruptcy():
    imn = cp.Notizia("Immunic sinks on Aubagio follow-on's multiple sclerosis failure", "IMUX", "Immunic", "altro",
                     "negativa", True, False)
    ok = "Immunic scende dopo il fallimento dello studio sul successore di Aubagio contro la sclerosi multipla."
    assert nr.valida(_f(imn), _answer(ok)) == [ok]


def test_a_fact_told_as_possible_is_refused():
    schd = cp.Notizia("Suddenly, Everyone Wants To Own SCHD (Rating Upgrade)", "SCHD", "Schwab U.S. Dividend Equity ETF",
                      "giudizio_analisti", "positiva", False, False)
    assert nr.valida(_f(schd), _answer("Si prevede un aggiustamento positivo del rating per SCHD.")) == [None]
    assert nr.valida(_f(schd), _answer("È possibile che il titolo di SCHD venga promosso dagli analisti.")) == [None]
    assert nr.scarto(UBER, "Uber Technologies potrebbe essere declassata da un analista di Arete Research.").startswith(
        "racconta come possibile")


def test_modal_hint_names_the_modal_words():
    assert "«about to»" in nr.modo("Fed is about to make a big mistake, experts say. Bitcoin tops $48,000")


def test_verify_pass_is_off_by_default():
    assert nr.VERIFICA is False  # measured 09/12 on Qwen3-4B: it drops more faithful sentences than wrong ones


async def test_verify_pass_drops_the_sentences_judged_unfaithful(monkeypatch):
    monkeypatch.setattr(nr, "VERIFICA", True)
    answers = iter([_answer("Uber Technologies viene bocciata da un analista di Arete Research.",
                            "Oggi è atteso un rialzo dei tassi da parte della Fed."),
                    json.dumps({"fedele": [True, False]})])
    bodies = []

    async def chat(body):
        bodies.append(body)
        return next(answers), 1.0

    frasi, info = await nr.narra_con(chat, "m", _f(UBER, FED))
    assert frasi == ["Uber Technologies viene bocciata da un analista di Arete Research.", None]
    assert info["verifica"] == [True, False]
    pairs = bodies[1]["messages"][1]["content"]
    assert "Arete Research Downgrades Uber" in pairs and "Oggi è atteso" in pairs


async def test_verify_pass_failing_keeps_the_checked_sentences(monkeypatch):
    monkeypatch.setattr(nr, "VERIFICA", True)
    answers = iter([_answer("Uber Technologies viene bocciata da un analista di Arete Research."), "non json"])

    async def chat(body):
        return next(answers), 1.0

    frasi, _ = await nr.narra_con(chat, "m", _f(UBER))
    assert frasi == ["Uber Technologies viene bocciata da un analista di Arete Research."]


def test_company_named_by_its_web_name_and_english_adverbs_refused():
    amzn = cp.Notizia("Amazon favored to build UK's biggest data center in Teesside", "AMZN", "Amazon.com",
                      "prodotto_contratto", "positiva", False, False)
    ok = "Amazon potrebbe costruire il più grande centro dati del Regno Unito, a Teesside."
    assert nr.valida(_f(amzn), _answer(ok)) == [ok]
    assert nr.scarto(UBER, "Uber Technologies è stata averly declassata da un analista di Arete.") == \
        "contiene una parola non italiana («averly»)"


def test_prompt_gives_the_riassunto_when_there_is_one():
    from dataclasses import replace

    uber = replace(UBER, riassunto="Arete Research boccia Uber con un giudizio di vendita.")
    f = cp.Fatti(edizione=USA, giorno=date(2026, 12, 9), notizie=[uber, FED])
    p = nr._prompt_notizie(f)
    assert "Arete Research boccia Uber" in p and "riassunto" in p
