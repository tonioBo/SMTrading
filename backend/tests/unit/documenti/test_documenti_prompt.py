"""Uso 6, the questions to the local model and the card built from its answers: a piece of the document gives facts,
red flags and an impact; the card keeps only the facts whose numbers are in the text and the red flags whose quote is
there (plus the rules'), the impact of the only piece or of the final summary question."""

import json

import pytest

from smtrading.documenti import prompt, testo

META = {"simbolo": "ACME", "tipo": "8-K", "voci": ["2.02"], "titolo": "Current report: Results", "data": "2026-12-01"}
TEXT = testo.normalizza(
    "ACME reported revenue of $1,234.5 million, up 12% year over year. The board approved a $500 million buyback. "
    "The company lowered its full-year guidance to $4.10 per share from $4.50.")


def test_request_piece_is_a_json_schema_question_with_the_piece():
    body = prompt.request_pezzo("qwen3-14b", META, "the piece text", 2, 3)
    assert body["model"] == "qwen3-14b" and body["temperature"] == 0
    assert body["response_format"]["type"] == "json_schema"
    schema = body["response_format"]["json_schema"]["schema"]
    assert set(schema["required"]) == {"fatti", "segnali_allarme", "impatto", "motivo"}
    user = body["messages"][-1]["content"]
    assert "the piece text" in user and "ACME" in user and "8-K" in user and "2.02" in user and "2 di 3" in user
    assert "alla lettera" in body["messages"][0]["content"]


def answer(**over) -> str:
    raw = {"fatti": [{"testo": "Ricavi 1,234.5 milioni di dollari (+12%)", "numeri": ["1,234.5", "12"]},
                     {"testo": "Riacquisto di azioni per 500 milioni", "numeri": ["500"]},
                     {"testo": "Utile per azione 3,99 dollari", "numeri": ["3.99"]}],
           "segnali_allarme": [{"tipo": "taglio_guidance",
                                "citazione": "lowered its full-year guidance to $4.10 per share"},
                               {"tipo": "going_concern", "citazione": "substantial doubt about the going concern"}],
           "impatto": "negativo", "motivo": "Guidance tagliata nonostante i ricavi in crescita"}
    raw.update(over)
    return json.dumps(raw)


def test_parse_piece():
    r = prompt.parse_pezzo(answer())
    assert r.impatto == "negativo" and r.motivo.startswith("Guidance")
    assert r.fatti[0].testo == "Ricavi 1,234.5 milioni di dollari (+12%)"
    assert r.fatti[0].numeri == ["1,234.5", "12"]
    assert [a[0] for a in r.allarmi] == ["taglio_guidance", "going_concern"]


@pytest.mark.parametrize("bad", ["not json", "[]", answer(impatto="forse"), answer(fatti="x")])
def test_parse_piece_rejects_bad_answers(bad):
    with pytest.raises(ValueError):
        prompt.parse_pezzo(bad)


def test_parse_piece_skips_bad_entries_and_unknown_flags():
    r = prompt.parse_pezzo(answer(fatti=[{"testo": ""}, "x", {"testo": "Ok 12%", "numeri": [12, None]}],
                                  segnali_allarme=[{"tipo": "boh", "citazione": "x"}, "y"]))
    assert [(f.testo, f.numeri) for f in r.fatti] == [("Ok 12%", ["12"])]
    assert r.allarmi == []


def test_card_keeps_verified_facts_and_quoted_flags():
    card = prompt.scheda([prompt.parse_pezzo(answer())], TEXT, "8-K", ["2.02"])
    assert [f["testo"] for f in card["fatti_chiave"]] == ["Ricavi 1,234.5 milioni di dollari (+12%)",
                                                         "Riacquisto di azioni per 500 milioni"]
    assert card["fatti_scartati"] == 1  # 3.99 is nowhere in the text
    assert card["impatto"] == "negativo" and card["motivo"].startswith("Guidance")
    assert card["segnali_allarme"] == [{"tipo": "taglio_guidance", "fonte": "modello",
                                        "citazione": "lowered its full-year guidance to $4.10 per share"}]


def test_card_numbers_in_the_fact_text_count_too():
    r = prompt.parse_pezzo(answer(fatti=[{"testo": "Ricavi 9,999 milioni", "numeri": []}]))
    assert prompt.scheda([r], TEXT, "8-K", [])["fatti_chiave"] == []


def test_card_of_several_pieces_dedupes_and_takes_the_summary_impact():
    a = prompt.parse_pezzo(answer())
    b = prompt.parse_pezzo(answer(impatto="positivo", segnali_allarme=[]))
    card = prompt.scheda([a, b], TEXT, "8-K", ["4.02"], sintesi=("neutro", "Effetti opposti"))
    assert len(card["fatti_chiave"]) == 2 and card["fatti_scartati"] == 2
    assert (card["impatto"], card["motivo"]) == ("neutro", "Effetti opposti")
    assert [f["tipo"] for f in card["segnali_allarme"]] == ["restatement", "taglio_guidance"]


def test_summary_question_and_answer():
    body = prompt.request_sintesi("m", META, [{"testo": "Ricavi +12%", "numeri": ["12"]}],
                                  [{"tipo": "diluizione", "fonte": "regola"}])
    assert "Ricavi +12%" in body["messages"][-1]["content"] and "diluizione" in body["messages"][-1]["content"]
    assert prompt.parse_sintesi(json.dumps({"impatto": "positivo", "motivo": " Buoni  conti "})) == (
        "positivo", "Buoni conti")
    with pytest.raises(ValueError):
        prompt.parse_sintesi(json.dumps({"impatto": "boh", "motivo": "x"}))


def test_version_names_prompt_and_model():
    assert prompt.version_of("qwen3-14b") == f"{prompt.PROMPT_VERSION}|qwen3-14b"
