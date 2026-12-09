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
