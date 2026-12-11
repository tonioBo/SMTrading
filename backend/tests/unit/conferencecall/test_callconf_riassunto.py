"""The summary card (uso n. 8): the transcript in pieces, the model's JSON read and cleaned, and every number checked
against the transcript (Italian values against English citations)."""

import json

import pytest

from smtrading.conferencecall import riassunto
from smtrading.conferencecall.riassunto import (
    leggi_json,
    normalizza,
    pezzi,
    riassumi,
    stesso_numero,
    verifica,
)

TRANSCRIPT = (
    "Operator: Good morning and welcome to Acme's third quarter 2026 earnings call.\n\n"
    "CEO: Revenue for the quarter was $3.2 billion, up 12% year over year. "
    "We are raising our full-year revenue guidance to $12.5 billion from $12.1 billion.\n\n"
    "CFO: Gross margin came in at 41.5 percent. Free cash flow was 1,234 million dollars.\n\n"
    "Analyst (Big Bank): Can you talk about tariffs and the China exposure?\n\n"
    "CEO: Tariffs remain a headwind; we expect about 50 basis points of margin pressure."
)


def card(**over):
    base = {
        "sintesi": "Trimestre sopra le attese, guidance alzata.",
        "guidance": [{"voce": "Ricavi 2026", "prima": "12,1 miliardi $", "ora": "12,5 miliardi $",
                      "direzione": "alzata",
                      "citazione": "raising our full-year revenue guidance to $12.5 billion from $12.1 billion"}],
        "numeri": [
            {"voce": "Ricavi del trimestre", "valore": "3,2 miliardi $",
             "citazione": "Revenue for the quarter was $3.2 billion"},
            {"voce": "Margine lordo", "valore": "41,5%", "citazione": "Gross margin came in at 41.5 percent"},
            {"voce": "Free cash flow", "valore": "1.234 milioni $",
             "citazione": "Free cash flow was 1,234 million dollars"},
            {"voce": "EPS", "valore": "1,05 $", "citazione": "Earnings per share were $1.05"},  # not in the call
            {"voce": "Crescita", "valore": "15%", "citazione": "up 12% year over year"},  # wrong number
        ],
        "tono": {"giudizio": "fiducioso", "perche": "Toni sicuri sulla domanda"},
        "domande_analisti": [{"tema": "Dazi e Cina", "risposta_in_breve": "Pressione di circa 50 punti base"}],
        "rischi": ["Dazi", "Esposizione alla Cina"],
    }
    base.update(over)
    return base


def test_pieces_cover_the_text_on_paragraph_boundaries():
    text = "\n\n".join(f"Paragraph {i} " + "word " * 50 for i in range(40))
    parts = pezzi(text, size=1000)
    assert len(parts) > 1 and all(len(p) <= 1000 for p in parts)
    assert " ".join(" ".join(parts).split()) == " ".join(text.split())
    assert pezzi("short", size=1000) == ["short"]
    long_para = "x" * 2500  # a paragraph longer than a piece is cut
    assert [len(p) for p in pezzi(long_para, size=1000)] == [1000, 1000, 500]


def test_read_json_in_fences_or_with_chatter():
    assert leggi_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert leggi_json('Ecco la scheda: {"a": {"b": 2}} spero vada bene') == {"a": {"b": 2}}
    with pytest.raises(ValueError):
        leggi_json("nessun json qui")
    with pytest.raises(ValueError):
        leggi_json("[1, 2]")


def test_normalize_drops_bad_items_and_caps():
    raw = card(guidance=[{"voce": "Ricavi", "direzione": "boh", "citazione": "x"}, "testo", {"voce": ""}],
               numeri=[{"voce": "Ricavi", "valore": 3.2, "citazione": "c"}, {"valore": "1"}],
               tono={"giudizio": "euforico", "perche": "x" * 2000}, rischi=["a", "", None, "b" * 900],
               domande_analisti="nessuna")
    out = normalizza(raw)
    assert out["guidance"] == [{"voce": "Ricavi", "prima": None, "ora": None, "direzione": None, "citazione": "x"}]
    assert out["numeri"] == [{"voce": "Ricavi", "valore": "3.2", "citazione": "c"}]
    assert out["tono"]["giudizio"] is None and len(out["tono"]["perche"]) <= 600
    assert out["rischi"][0] == "a" and len(out["rischi"]) == 2 and len(out["rischi"][1]) <= 400
    assert out["domande_analisti"] == []
    assert normalizza({})["sintesi"] == ""


@pytest.mark.parametrize("a,b,same", [("3,2 miliardi $", "$3.2 billion", True), ("41,5%", "41.5 percent", True),
                                      ("1.234 milioni", "1,234 million", True), ("15%", "up 12%", False),
                                      ("12,5", "12.5 and 12.1", True), ("nessun numero", "3.2", False),
                                      ("1,05", "$1.05", True), ("2026", "1,234", False)])
def test_same_number(a, b, same):
    assert stesso_numero(a, b) is same


def test_verify_marks_each_number_and_guidance():
    out = verifica(normalizza(card()), TRANSCRIPT)
    v = {n["voce"]: n["verificato"] for n in out["numeri"]}
    assert v == {"Ricavi del trimestre": True, "Margine lordo": True, "Free cash flow": True, "EPS": False,
                 "Crescita": False}
    assert out["numeri_verificati"] == 3 and out["numeri_totali"] == 5
    assert out["guidance"][0]["verificata"] is True
    # punctuation, case and curly quotes of the citation do not matter; a too short citation proves nothing
    out = verifica(normalizza(card(numeri=[
        {"voce": "R", "valore": "3,2", "citazione": "“revenue for the quarter was $3.2 billion,”"},
        {"voce": "S", "valore": "12%", "citazione": "12%"}])), TRANSCRIPT)
    assert [n["verificato"] for n in out["numeri"]] == [True, False]


def test_request_bodies():
    body = riassunto.body_pezzo("qwen3-14b", "ACME", "testo", 1, 3)
    assert body["model"] == "qwen3-14b" and body["temperature"] == 0
    assert "JSON" in body["messages"][0]["content"] and "italiano" in body["messages"][0]["content"]
    assert "ACME" in body["messages"][1]["content"] and "parte 2 di 3" in body["messages"][1]["content"]
    body = riassunto.body_sintesi("qwen3-14b", "ACME", [{"sintesi": "a"}, {"sintesi": "b"}])
    assert '"sintesi": "a"' in body["messages"][1]["content"]


async def test_summarise_one_piece_and_many():
    asked = []

    async def chat(body):
        asked.append(body)
        return json.dumps(card())

    out = await riassumi(chat, "m", "ACME", TRANSCRIPT)
    assert len(asked) == 1 and out["parti"] == 1 and out["modello"] == "m" and out["numeri_verificati"] == 3

    asked.clear()
    long = "\n\n".join([TRANSCRIPT] * 3)
    out = await riassumi(chat, "m", "ACME", long, size=len(TRANSCRIPT) + 10)
    assert len(asked) == 4 and out["parti"] == 3  # three pieces, then the synthesis
    assert "parziali" in asked[-1]["messages"][1]["content"].lower()
    assert out["numeri_verificati"] == 3  # always checked against the whole transcript


async def test_summarise_bad_answer_raises():
    async def chat(body):
        return "non so"

    with pytest.raises(ValueError):
        await riassumi(chat, "m", "ACME", TRANSCRIPT)
