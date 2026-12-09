"""The local model's question (round 2 of the spike, symbol free) and the checks made in code: the «grave» rule and
the verification of the symbol the model named."""

import json

import pytest

from smtrading.newsllm import prompt, rules
from smtrading.newsllm.prompt import Card


def card(**kw) -> Card:
    base = {"motivo": "x", "simbolo": None, "tipo": "altro", "direzione": "neutra", "grave": False,
            "importanza": 1}
    return Card(**{**base, **kw})


def test_body_has_free_symbol_schema_and_ten_examples():
    body = prompt.request_body("qwen3-4b-instruct-2507", "Tesla Falls 3% as BNP Paribas Downgrades", ["BNP.PA"])
    assert body["model"] == "qwen3-4b-instruct-2507"
    assert body["temperature"] == 0
    msgs = body["messages"]
    assert len(msgs) == 22 and msgs[0]["role"] == "system"
    assert msgs[-1] == {"role": "user", "content": "Titolo: Tesla Falls 3% as BNP Paribas Downgrades\n"
                                                    "Etichette della fonte: BNP.PA"}
    schema = body["response_format"]["json_schema"]["schema"]
    assert schema["properties"]["simbolo"]["type"] == ["string", "null"]
    assert "enum" not in schema["properties"]["simbolo"]
    assert schema["properties"]["tipo"]["enum"] == list(prompt.TIPI) and len(prompt.TIPI) == 11
    # the Delta example names Delta freely, not the wrong tag
    delta = [json.loads(m["content"]) for m in msgs if m["role"] == "assistant"
             and "Delta" in json.loads(m["content"])["motivo"]]
    assert delta and delta[0]["simbolo"] == "DAL"
    assert prompt.request_body("m", "t", [])["messages"][-1]["content"].endswith("Etichette della fonte: nessuna")


def test_parse_answer_valid_and_invalid():
    ok = prompt.parse_answer(json.dumps({"motivo": "Downgrade", "simbolo": "tsla ", "tipo": "giudizio_analisti",
                                         "direzione": "negativa", "grave_negativa": True, "importanza": 3}))
    assert ok == Card(motivo="Downgrade", simbolo="TSLA", tipo="giudizio_analisti", direzione="negativa",
                      grave=True, importanza=3)
    assert prompt.parse_answer(json.dumps({"motivo": "m", "simbolo": "", "tipo": "macro", "direzione": "neutra",
                                           "grave_negativa": False, "importanza": 2})).simbolo is None
    for bad in ("non json", json.dumps({"motivo": "m", "simbolo": None, "tipo": "macro", "direzione": "neutra",
                                        "grave_negativa": False, "importanza": 4}),
                json.dumps({"motivo": "m", "simbolo": None, "tipo": "boh", "direzione": "neutra",
                            "grave_negativa": False, "importanza": 1}),
                json.dumps([1, 2])):
        with pytest.raises(ValueError):
            prompt.parse_answer(bad)


def test_rule_grave_keywords():
    assert rules.rule_grave("BNP Paribas cuts Tesla to Underperform", card(direzione="negativa"), "TSLA")
    assert rules.rule_grave("Stellantis taglia le stime 2026, il titolo crolla", card(direzione="negativa"), None)
    assert rules.rule_grave("Morgan Stanley downgrades Nike", card(), None)
    brutal = "BNP Paribas Sends Brutal Warning on Tesla Stock"
    assert rules.rule_grave(brutal, card(direzione="negativa"), "TSLA")
    assert not rules.rule_grave(brutal, card(direzione="neutra"), "TSLA")
    assert not rules.rule_grave("Coca-Cola sponsors youth soccer tournament", card(direzione="positiva"), "KO")
    # negative guidance / capital / legal news on a verified symbol, even without a keyword
    assert rules.rule_grave("Aon updates full-year outlook", card(direzione="negativa", tipo="stime_guidance"), "AON")
    assert not rules.rule_grave("Aon updates full-year outlook", card(direzione="negativa", tipo="stime_guidance"),
                                None)


def test_rule_grave_keywords_are_whole_words():
    """«charged», «halted», «suspend»… only as words (or their start): a positive headline is not a real-money alert."""
    for title in ("Tesla's supercharged sales lift the stock", "Apple's recharged iPhone cycle",
                  "Patient discharged early thanks to new device", "Nvidia unhalted rally continues"):
        assert not rules.rule_grave(title, card(direzione="positiva"), "TSLA"), title
    for title in ("Former CFO charged with fraud", "Trading in Acme halted", "Acme suspends dividend",
                  "Banca sospesa dalle negoziazioni"):
        assert rules.rule_grave(title, card(direzione="negativa"), None), title


def test_verify_free_symbol_beats_wrong_tag():
    title = "Tesla Falls 3% as BNP Paribas Downgrades on SpaceX Merger Collapse"
    assert rules.verify_symbol("TSLA", ["BNP.PA"], title, {"TSLA": "Tesla, Inc."}) == "TSLA"
    assert rules.verify_symbol("BNP.PA", ["BNP.PA"], "BNP Paribas profit rises", {}) == "BNP.PA"


def test_verify_rejects_invented_ticker_not_cited():
    title = "Ducommun: 3 Key Takeaways for Long-Term Investors"
    assert rules.verify_symbol("DUK", ["AIR.PA"], title, {"DUK": "Duke Energy Corporation"}) is None


def test_verify_keeps_mi_suffix():
    assert rules.verify_symbol("STLA", ["STLA.MI"], "Stellantis taglia le stime", {}) == "STLA.MI"
    assert rules.verify_symbol("ISP", [], "Intesa Sanpaolo, utile record", {"ISP.MI": "Intesa Sanpaolo"}) == "ISP.MI"


def test_verify_not_in_catalog_nor_tags():
    assert rules.verify_symbol("ZZZZ", [], "ZZZZ soars on deal", {}) is None
    assert rules.verify_symbol(None, ["AAPL"], "Apple news", {"AAPL": "Apple Inc."}) is None


def test_verify_cited_by_ticker_word():
    assert rules.verify_symbol("NVDA", [], "Stock Market Today: NVDA slides", {"NVDA": "NVIDIA Corporation"}) == "NVDA"
    # a common English word as a ticker is not a citation
    assert rules.verify_symbol("ON", [], "Fed to decide ON rates", {"ON": "ON Semiconductor Corporation"}) is None


def test_cited_generic_first_word_not_enough():
    name = "Bank of America Corporation"
    assert not rules.cited("Bank stocks fall after Fed", "BAC", name)
    assert rules.cited("Bank of America raises dividend", "BAC", name)
    assert rules.cited("Tesla Falls 3%", "TSLA", "Tesla, Inc.")
    assert rules.name_core("Intesa Sanpaolo S.p.A.") == "intesa sanpaolo"


def test_summary_fits_telegram_in_utf16_units():
    """Telegram counts UTF-16 units: a summary of emoji-heavy titles still fits the outbox's limit."""
    from smtrading.newsllm.alerts import SUMMARY_MAX, render_summary
    from smtrading.telegram.render import utf16_len

    text = render_summary([(f"S{i}", "🚀" * 120) for i in range(60)])
    assert utf16_len(text) <= SUMMARY_MAX and "… e altre" in text
