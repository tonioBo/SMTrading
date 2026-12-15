"""The digest's checks (uso 4, spec 2026-12-11-riassunti-agenti): every number and every ticker of the model's text
must come from the inputs, every source cited must exist; anything else drops the digest."""

import json

from smtrading.newsllm import riassunti_verifica as v

INPUTS = """SIMBOLO: ENI.MI (Eni S.p.A.)
MERCATO: chiusura 2026-12-10 14.235; precedente 13.9; variazione 1g 2.41%; variazione 5g -3.5%
EVENTI:
[e1] 2026-12-15 earnings: Eni Q4 results (EPS stimato 0.42)
NOTIZIE (2):
[n1] 2026-12-11 08:10 · Reuters · Eni raises buyback to 1,500 million euros · tipo=capitale_dividendi direzione=positiva grave=no
[n2] 2026-12-11 09:30 · ANSA · Eni, FDA-style probe? No: CONSOB asks for documents · tipo=legale_regolatorio direzione=negativa grave=sì
"""
REFS = {"n1", "n2", "e1"}


def ans(testo="Eni alza il riacquisto di azioni a 1.500 milioni (n1); la CONSOB chiede documenti.",
        punti=None, tono="misto") -> str:
    return json.dumps({"testo": testo, "punti": punti if punti is not None else [
        {"fatto": "Riacquisto portato a 1500 milioni di euro", "fonti": ["n1"]},
        {"fatto": "CONSOB chiede documenti", "fonti": ["n2"]}], "tono": tono})


def test_good_answer_passes():
    out, why = v.verify(ans(), INPUTS, REFS)
    assert why is None
    assert out["tono"] == "misto" and len(out["punti"]) == 2 and out["punti"][0]["fonti"] == ["n1"]


def test_numbers_with_comma_dot_thousands_and_sign():
    for t in ("Chiusura a 14,235, in rialzo del 2,41%.", "Calo del 3,5% in cinque giorni.",
              "Utili attesi il 15/12 con EPS stimato 0,42.", "Riacquisto da 1.500 milioni."):
        _, why = v.verify(ans(testo=t), INPUTS, REFS)
        assert why is None, (t, why)


def test_invented_number_drops_the_digest():
    out, why = v.verify(ans(testo="Il titolo sale del 7,3% dopo l'annuncio."), INPUTS, REFS)
    assert out is None and "7,3" in why
    out, why = v.verify(ans(punti=[{"fatto": "Riacquisto da 2000 milioni", "fonti": ["n1"]}]), INPUTS, REFS)
    assert out is None and "2000" in why


def test_source_refs_are_not_numbers_but_must_exist():
    out, why = v.verify(ans(punti=[{"fatto": "Riacquisto", "fonti": ["n9"]}]), INPUTS, REFS)
    assert out is None and "n9" in why
    out, why = v.verify(ans(punti=[{"fatto": "Riacquisto", "fonti": []}]), INPUTS, REFS)
    assert out is None


def test_tickers_and_acronyms():
    assert v.verify(ans(testo="ENI.MI: la CONSOB chiede documenti; nessun effetto per la BCE."), INPUTS, REFS)[1] is None
    out, why = v.verify(ans(testo="Come ENEL.MI, anche Eni alza il riacquisto."), INPUTS, REFS)
    assert out is None and "ENEL.MI" in why
    out, why = v.verify(ans(testo="Eni e TTE annunciano un accordo."), INPUTS, REFS)
    assert out is None and "TTE" in why


def test_malformed_answers():
    assert v.verify("non è json", INPUTS, REFS)[0] is None
    assert v.verify(ans(tono="euforico"), INPUTS, REFS)[0] is None
    assert v.verify(ans(testo="   "), INPUTS, REFS)[0] is None
    assert v.verify(ans(testo="Eni. " * 400), INPUTS, REFS)[0] is None
    assert v.verify(ans(punti=[{"fatto": "x", "fonti": ["n1"]}] * 9), INPUTS, REFS)[0] is None
    # a JSON wrapped in a code fence is read
    assert v.verify("```json\n" + ans() + "\n```", INPUTS, REFS)[1] is None


def test_numbers_extracted():
    assert v.numbers("n1 e2 a 1.500,5 (-3,5%) il 15/12") == ["1.500,5", "3,5", "15", "12"]


def test_chinese_words_in_the_italian_text_drop_the_digest():
    """E9: «Un漏洞 su Coinbase» seen in the readings; a digest for the agents with CJK characters is dropped too."""
    out, why = v.verify(ans(testo="Eni alza il riacquisto (n1); la CONSOB chiede文件."), INPUTS, REFS)
    assert out is None and why == "caratteri cinesi o giapponesi nel testo"
    out, why = v.verify(ans(punti=[{"fatto": "CONSOB chiede文件", "fonti": ["n2"]}]), INPUTS, REFS)
    assert out is None and why == "caratteri cinesi o giapponesi nel testo"
