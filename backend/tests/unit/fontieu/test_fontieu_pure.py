"""Fonti europee (uso 5): the feed reader (RSS 2.0 and Atom), the registry of sources and its checks, the symbol
linking over the titles of interest, the model's question and the verification of its answer."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from smtrading.fontieu import feed, fonti, prompt, simboli

RSS = b"""<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0"><channel><title>ECB</title>
<item><title> Christine Lagarde: Interview with <b>Le Monde</b> </title>
<link>https://www.ecb.europa.eu/press/inter/2026/html/x.en.html?utm_source=rss#top</link>
<pubDate>Thu, 10 Dec 2026 08:00:00 +0100</pubDate>
<description>&lt;p&gt;Interview with &lt;b&gt;Christine Lagarde&lt;/b&gt;&lt;/p&gt;</description></item>
<item><title>No date</title><link>https://example.test/a</link></item>
<item><title></title><link>https://example.test/b</link><pubDate>Thu, 10 Dec 2026 08:00:00 +0100</pubDate></item>
</channel></rss>"""

ATOM = b"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>Enel IR</title>
<entry><title>Enel: risultati dei primi nove mesi 2026</title>
<link rel="alternate" href="https://www.enel.example/it/comunicati/9m-2026"/>
<updated>2026-11-06T18:30:00+01:00</updated>
<summary type="html">Ricavi in crescita</summary></entry>
<entry><title>Senza link</title><updated>2026-11-06T18:30:00Z</updated></entry>
</feed>"""


def test_rss_items_are_read_cleaned_and_incomplete_ones_skipped():
    voci = feed.parse_feed(RSS)
    assert len(voci) == 1
    v = voci[0]
    assert v.titolo == "Christine Lagarde: Interview with Le Monde"
    assert v.link == "https://www.ecb.europa.eu/press/inter/2026/html/x.en.html"
    assert v.pubblicata == datetime(2026, 12, 10, 7, 0, tzinfo=UTC)
    assert v.sommario == "Interview with Christine Lagarde"


def test_atom_entries_are_read():
    voci = feed.parse_feed(ATOM)
    assert [(v.titolo, v.link, v.pubblicata, v.sommario) for v in voci] == [
        ("Enel: risultati dei primi nove mesi 2026", "https://www.enel.example/it/comunicati/9m-2026",
         datetime(2026, 11, 6, 17, 30, tzinfo=UTC), "Ricavi in crescita")]


def test_a_feed_with_entities_or_not_a_feed_is_refused():
    with pytest.raises(feed.FeedError):
        feed.parse_feed(b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x "y">]><rss><channel/></rss>')
    with pytest.raises(feed.FeedError):
        feed.parse_feed(b"<html><body>no</body></html>")
    with pytest.raises(feed.FeedError):
        feed.parse_feed(b"not xml")


def test_registry_every_source_has_terms_and_none_is_italian_press_without_a_check():
    codes = [f.codice for f in fonti.FONTI_BASE]
    assert codes == ["bce_comunicati", "ansa_economia", "cnmv_ip", "cnmv_oir"]
    by = {f.codice: f for f in fonti.FONTI_BASE}
    assert by["bce_comunicati"].esito_termini == "consentita" and by["bce_comunicati"].lingua == "en"
    assert by["ansa_economia"].esito_termini == "dubbia" and by["ansa_economia"].lingua == "it"
    for f in fonti.FONTI_BASE:
        assert f.url.startswith("https://") and f.termini
    assert "sole24ore" not in " ".join(f.url for f in fonti.FONTI_BASE)


def test_company_feed_is_validated():
    f = fonti.fonte_ir({"codice": "enel", "nome": "Enel comunicati", "url": "https://www.enel.example/rss",
                        "lingua": "IT", "paese": "IT", "simbolo": "enel.mi", "termini": "letti il 11/12"})
    assert (f.codice, f.lingua, f.simbolo, f.esito_termini) == ("ir:enel", "it", "ENEL.MI", "da_verificare")
    for bad in ({"codice": "Enel X", "nome": "n", "url": "https://a.example/rss", "lingua": "it"},
                {"codice": "enel", "nome": "n", "url": "http://a.example/rss", "lingua": "it"},
                {"codice": "enel", "nome": "n", "url": "https://a.example/rss", "lingua": "italiano"},
                {"codice": "enel", "nome": "", "url": "https://a.example/rss", "lingua": "it"},
                {"codice": "enel", "nome": "n", "url": "https://localhost/rss", "lingua": "it"}):
        with pytest.raises(ValueError):
            fonti.fonte_ir(bad)


def test_symbols_linked_only_when_cited():
    interesse = {"ENEL.MI": "Enel S.p.A.", "ISP.MI": "Intesa Sanpaolo S.p.A.", "SAP.DE": "SAP SE",
                 "ASML.AS": "ASML Holding N.V."}
    assert simboli.collega("Enel: risultati dei primi nove mesi; Intesa Sanpaolo stabile", interesse) == [
        "ENEL.MI", "ISP.MI"]
    assert simboli.collega("ASML raises guidance", interesse) == ["ASML.AS"]
    assert simboli.collega("La BCE lascia i tassi invariati", interesse) == []


def test_request_body_and_answer_checks():
    cands = {"ENEL.MI": "Enel S.p.A.", "ISP.MI": "Intesa Sanpaolo S.p.A."}
    body = prompt.request_body("qwen3-14b", "Enel beats estimates", "Revenue up", "en", cands)
    assert body["model"] == "qwen3-14b" and body["temperature"] == 0
    user = body["messages"][-1]["content"]
    assert "Enel beats estimates" in user and "ENEL.MI — Enel S.p.A." in user and "Lingua: en" in user
    schema = body["response_format"]["json_schema"]["schema"]
    assert set(schema["required"]) == {"titolo_it", "sommario_it", "simboli"}

    ans = prompt.parse_answer(json.dumps({"titolo_it": "Enel batte le stime", "sommario_it": "Ricavi in crescita",
                                          "simboli": ["enel.mi", "TSLA", "ISP.MI"]}))
    assert ans.titolo_it == "Enel batte le stime" and ans.simboli == ["ENEL.MI", "TSLA", "ISP.MI"]
    # verified: in the list and cited in the original text
    assert prompt.verifica(ans.simboli, "Enel beats estimates", "Revenue up", cands) == ["ENEL.MI"]
    with pytest.raises(ValueError):
        prompt.parse_answer("non json")
    with pytest.raises(ValueError):
        prompt.parse_answer(json.dumps({"titolo_it": "", "sommario_it": None, "simboli": []}))
    ok = prompt.parse_answer('```json\n{"titolo_it": "T", "sommario_it": null, "simboli": "x"}\n```')
    assert ok.titolo_it == "T" and ok.sommario_it is None and ok.simboli == []


CNMV = (Path(__file__).parents[2] / "fixtures" / "fontieu" / "rss_cnmv_oir.xml").read_bytes()


def test_rss_element_names_in_any_case_cnmv():
    # CNMV (Spanish regulator): <Channel>, <Title>; a real sample of 11/12/2026, trimmed to three items
    voci = feed.parse_feed(CNMV)
    assert [(v.titolo, v.link, v.pubblicata) for v in voci] == [
        ("ENCE ENERGIA Y CELULOSA, S.A.",
         "https://www.cnmv.es/Portal/Otra-Informacion-Relevante/Resultado-OIR.aspx?nreg=44028",
         datetime(2026, 12, 11, 11, 52, 56, tzinfo=UTC)),
        ("UNICAJA BANCO, S.A.",
         "https://www.cnmv.es/Portal/Otra-Informacion-Relevante/Resultado-OIR.aspx?nreg=44027",
         datetime(2026, 12, 11, 11, 46, 25, tzinfo=UTC)),
        ("BNP PARIBAS ISSUANCE, B.V.",
         "https://www.cnmv.es/Portal/Otra-Informacion-Relevante/Resultado-OIR.aspx?nreg=44026",
         datetime(2026, 12, 11, 11, 41, 38, tzinfo=UTC))]
    # a line break of the summary is a separator, never two words glued together
    assert voci[1].sommario == "12:46 11/12/2026 Otra información relevante — La sociedad informa del requerimiento MREL"
    upper = b'<?xml version="1.0"?><RSS version="2.0"><CHANNEL><ITEM><TITLE>T</TITLE><LINK>https://x.example/1</LINK>' \
            b'<PUBDATE>Fri, 11 Dec 2026 11:52:56 GMT</PUBDATE><DESCRIPTION>d</DESCRIPTION></ITEM></CHANNEL></RSS>'
    assert [(v.titolo, v.link, v.sommario) for v in feed.parse_feed(upper)] == [("T", "https://x.example/1", "d")]


def test_cnmv_sources_in_the_registry_issuer_headline():
    by = {f.codice: f for f in fonti.FONTI_BASE}
    for code in ("cnmv_ip", "cnmv_oir"):
        f = by[code]
        assert f.url.startswith("https://www.cnmv.es/portal/") and f.url.endswith("/RSS.asmx/GetNoticiasCNMV")
        assert (f.lingua, f.paese, f.esito_termini, f.emittente_nel_titolo) == ("es", "ES", "consentita", True)
        assert "libre uso privado" in f.termini
    assert not by["bce_comunicati"].emittente_nel_titolo
    v = feed.parse_feed(CNMV)[1]
    assert feed.titolo_emittente(v) == ("UNICAJA BANCO, S.A.: Otra información relevante — "
                                        "La sociedad informa del requerimiento MREL")
    # linked to the issuer by its name, not to another title of interest
    interesse = {"UNI.MC": "Unicaja Banco, S.A.", "ENEL.MI": "Enel S.p.A.", "SAN.MC": "Banco Santander, S.A."}
    assert simboli.collega(f"{feed.titolo_emittente(v)}\n{v.sommario}", interesse) == ["UNI.MC"]
    ence = feed.parse_feed(CNMV)[0]
    assert simboli.collega(f"{feed.titolo_emittente(ence)}\n{ence.sommario}", interesse) == []
