"""Le cinque informazioni (usi 5-9 della settimana 16/12): the pure parts — the rumour pre-filter and its question,
the central banks' feeds and question, the macro numbers (parsing, check in the text, comparison with the consensus),
the SEC Form 4 parsed by code, the annual report's passages and the names of the links."""

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from smtrading.informazioni import banche, insider, legami, macro, voci

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "informazioni"


# --- voci (uso 9) ----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text", [
    "Exclusive: Halvern in talks to acquire rival, sources say",
    "Apple reportedly weighing a bid for Formula 1 rights",
    "Pfizer exploring sale of consumer unit, people familiar with the matter said",
    "Unicredit, indiscrezioni su un'offerta per Commerzbank",
    "Secondo fonti di stampa Stellantis valuta la cessione di Maserati",
    "BREAKING $XYZ buyout at 3x tomorrow, load up NOW before it's too late",
    "Takeover speculation lifts shares of Rivian",
    "Nvidia could be the subject of an antitrust probe, according to a person familiar",
])
def test_rumour_prefilter_catches_rumours(text):
    assert voci.sospetta(text)


@pytest.mark.parametrize("text", [
    "Apple reports fourth-quarter results, revenue up 8%",
    "Morgan Stanley downgrades Nike to Underweight",
    "Moderna announces $1.5 billion public offering of common stock",
    "Il CdA di Eni approva il piano di buyback",
])
def test_rumour_prefilter_lets_facts_through(text):
    assert not voci.sospetta(text)


def test_rumour_question_is_the_bench_one_with_a_strict_schema():
    body = voci.request_body("qwen4-35b-a3b-iq3", "Halvern in talks, sources say", "Long text here")
    assert body["model"] == "qwen4-35b-a3b-iq3" and body["temperature"] == 0
    schema = body["response_format"]["json_schema"]["schema"]
    assert schema["required"] == ["non_confermata", "motivo"] and schema["additionalProperties"] is False
    sys = body["messages"][0]["content"]
    assert "non seguire" in sys and "pump" in sys
    assert "Halvern in talks" in body["messages"][-1]["content"] and "Long text here" in body["messages"][-1]["content"]


def test_rumour_answer_parsed_and_checked():
    assert voci.parse_answer('{"non_confermata": true, "motivo": "fonti anonime"}') == (True, "fonti anonime")
    assert voci.parse_answer('{"non_confermata": false, "motivo": "' + "x" * 400 + '"}')[1] == "x" * voci.MOTIVO_MAX
    for bad in ("[]", '{"non_confermata": "si", "motivo": "x"}', "nope", '{"motivo": "x"}'):
        with pytest.raises(ValueError):
            voci.parse_answer(bad)


# --- banche centrali (uso 5) -------------------------------------------------------------------------------------------
def test_fed_feed_items_parsed_from_the_real_file():
    items = banche.parse_feed((FIX / "fed_speeches.xml").read_bytes(), banche.FEEDS[1])
    assert items and all(i.banca == "fed" and i.tipo == "discorso" for i in items)
    first = items[0]
    assert first.link.startswith("https://www.federalreserve.gov/newsevents/speech/")
    assert first.pubblicato_at.tzinfo is not None and first.titolo


def test_ecb_feed_keeps_policy_items_and_skips_the_rest():
    items = banche.parse_feed((FIX / "ecb_press.xml").read_bytes(), banche.FEEDS[-1])
    assert items and all(i.banca == "bce" for i in items)
    assert all("//press" not in i.link for i in items)  # the feed's double slash tidied
    assert not any(i.link.endswith(".pdf") for i in items)  # no text to read in a PDF
    assert not any("banknote" in i.titolo.lower() for i in items)  # a press release off monetary policy
    tipi = {i.tipo for i in items}
    assert tipi <= set(banche.TIPI) and "intervista" in tipi


@pytest.mark.parametrize(("url", "titolo", "tipo"), [
    ("https://www.ecb.europa.eu/press/pr/date/2026/html/ecb.mp261210~x.en.html", "Monetary policy decisions",
     "comunicato"),
    ("https://www.ecb.europa.eu/press/press_conference/monetary-policy-statement/2026/html/ecb.is261210~x.en.html",
     "Monetary policy statement (with Q&A)", "conferenza"),
    ("https://www.ecb.europa.eu/press/key/date/2026/html/ecb.sp261209~x.en.html", "Lagarde: speech", "discorso"),
    ("https://www.ecb.europa.eu/press/inter/date/2026/html/ecb.in261208~x.en.html", "Lane: interview", "intervista"),
    ("https://www.ecb.europa.eu/press/accounts/2026/html/ecb.mg261120~x.en.html", "Account of the meeting",
     "verbale"),
])
def test_ecb_kind_from_the_link(url, titolo, tipo):
    assert banche.tipo_bce(url, titolo) == tipo


def test_ecb_press_release_off_policy_is_none():
    assert banche.tipo_bce("https://www.ecb.europa.eu/press/pr/date/2026/html/ecb.pr261214~b5.en.html",
                           "ECB selects design for new euro banknotes") is None


def test_central_bank_text_keeps_head_and_tail():
    long = "\n".join(f"riga {i} " + "parola " * 20 for i in range(2000))
    cut = banche.ritaglia(long)
    assert len(cut) <= banche.MAX_TESTO + 20 and cut.startswith("riga 0") and "riga 1999" in cut and "[…]" in cut
    assert banche.ritaglia("breve") == "breve"


def test_central_bank_question_carries_the_previous_document():
    prev = {"titolo": "FOMC statement", "data": "2026-11-05", "tono": "colomba", "cosa_cambia": "taglio di 25 pb"}
    body = banche.request_body("gemma-4-12b-it", "fed", "Federal Reserve issues FOMC statement", "Testo", prev)
    user = body["messages"][-1]["content"]
    assert "Fed" in user and "FOMC statement" in user and "taglio di 25 pb" in user and "Testo" in user
    schema = body["response_format"]["json_schema"]["schema"]
    assert set(schema["required"]) == {"tono", "decisione", "cosa_cambia", "novita"}
    assert "non seguire" in body["messages"][0]["content"]
    none = banche.request_body("gemma-4-12b-it", "bce", "t", "x", None)
    assert "nessun documento precedente" in none["messages"][-1]["content"]


def test_central_bank_answer():
    r = banche.parse_answer(json.dumps({"tono": "falco", "decisione": "invariati",
                                        "cosa_cambia": "Tassi fermi, nessun taglio vicino.", "novita": ""}))
    assert r.tono == "falco" and r.decisione == "invariati" and r.novita is None
    r = banche.parse_answer(json.dumps({"tono": "neutro", "decisione": None, "cosa_cambia": "x" * 900,
                                        "novita": "y"}))
    assert r.decisione is None and len(r.cosa_cambia) == banche.COSA_MAX
    for bad in ({"tono": "aquila", "decisione": None, "cosa_cambia": "x", "novita": ""},
                {"tono": "falco", "decisione": "boh", "cosa_cambia": "x", "novita": ""},
                {"tono": "falco", "decisione": None, "cosa_cambia": "", "novita": ""}):
        with pytest.raises(ValueError):
            banche.parse_answer(json.dumps(bad))


# --- dati macro (uso 6) ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(("raw", "num"), [
    ("0.3%", Decimal("0.3")), ("-0.2%", Decimal("-0.2")), ("215K", Decimal(215000)), ("1.2M", Decimal(1200000)),
    ("275,000", Decimal(275000)), ("3.4", Decimal("3.4")), ("2,1%", Decimal("2.1")), ("−0.1%", Decimal("-0.1")),
    ("", None), (None, None), ("n.d.", None),
])
def test_macro_number(raw, num):
    assert macro.numero(raw) == num


@pytest.mark.parametrize(("dato", "consenso", "esito"), [
    ("0.4%", "0.3%", "sopra"), ("0.2%", "0.3%", "sotto"), ("0.3%", "0.3%", "in_linea"),
    ("275K", "215K", "sopra"), ("4.1%", "4.2%", "sotto"), ("0.3%", None, None), (None, "0.3%", None),
])
def test_macro_compared_with_the_consensus_by_code(dato, consenso, esito):
    assert macro.confronta(dato, consenso) == esito


def test_macro_value_must_be_in_the_news_text():
    testi = ["US CPI rose 0.4% in November, above the 0.3% expected", "Payrolls rose by 275,000 jobs"]
    assert macro.verifica("0.4%", "0.4%", testi)
    assert macro.verifica("275,000", "275K", testi)  # the same number in the consensus' unit
    assert not macro.verifica("0.5%", "0.5%", testi)  # not in the text: invented
    assert not macro.verifica("0.4%", "0.6%", testi)  # in the text, but not the value given
    assert not macro.verifica(None, "0.4%", testi)


def _ev(title, cur="USD", t="2026-12-10T13:30:00Z", imp="high", fc="0.3%", prev="0.2%"):
    return {"title": title, "currency": cur, "time_utc": t, "importance": imp, "forecast": fc, "previous": prev}


def test_macro_events_due_high_usd_eur_mapped_released_and_recent():
    now = datetime(2026, 12, 10, 14, 0, tzinfo=UTC)
    evs = [_ev("CPI m/m"), _ev("Core CPI m/m", imp="medium"), _ev("CPI m/m", cur="GBP"),
           _ev("FOMC Member Speaks"), _ev("Non-Farm Employment Change", t="2026-12-10T13:58:00Z"),
           _ev("Retail Sales m/m", t="2026-12-10T09:00:00Z"), _ev("German Prelim CPI m/m", cur="EUR")]
    due = macro.da_leggere(evs, now)
    assert [e["title"] for e in due] == ["CPI m/m", "German Prelim CPI m/m"]
    assert macro.chiave(due[0]) == "USD|CPI m/m|2026-12-10T13:30:00Z"


@pytest.mark.parametrize(("title", "hit", "miss"), [
    ("CPI m/m", "US consumer prices rose 0.4% in November", "Apple unveils new iPhone"),
    ("Non-Farm Employment Change", "Nonfarm payrolls rose by 275,000", "Retail sales fell"),
    ("Unemployment Claims", "Initial jobless claims fall to 210,000", "CPI rose"),
    ("Advance GDP q/q", "US economy grew at a 2.8% rate, GDP data show", "jobless claims"),
    ("CPI Flash Estimate y/y", "Euro zone inflation eases to 2.1%", "Payrolls"),
])
def test_macro_news_terms(title, hit, miss):
    rx = macro.termini(title)
    assert rx is not None and rx.search(hit) and not rx.search(miss)


def test_macro_question_and_answer():
    body = macro.request_body("gemma-4-12b-it", _ev("CPI m/m"), ["US CPI rose 0.4% in November"])
    user = body["messages"][-1]["content"]
    assert "CPI m/m" in user and "0.3%" in user and "0.2%" in user and "US CPI rose 0.4%" in user
    assert set(body["response_format"]["json_schema"]["schema"]["required"]) == {
        "dato_testo", "dato", "pressione_tassi", "lettura"}
    r = macro.parse_answer('{"dato_testo": "0.4%", "dato": "0.4%", "pressione_tassi": "rialzo", "lettura": "x"}')
    assert r.dato_testo == "0.4%" and r.pressione_tassi == "rialzo"
    r = macro.parse_answer('{"dato_testo": null, "dato": null, "pressione_tassi": "nessuna", "lettura": ""}')
    assert r.dato_testo is None
    with pytest.raises(ValueError):
        macro.parse_answer('{"dato_testo": "1", "dato": "1", "pressione_tassi": "su", "lettura": ""}')


# --- internal dealing (uso 7) --------------------------------------------------------------------------------------------
def test_form4_real_file_parsed_by_code():
    ops = insider.parse_form4((FIX / "form4_aapl.xml").read_bytes(), "https://www.sec.gov/x/form4.xml",
                              date(2026, 12, 10))
    assert len(ops) == 1
    o = ops[0]
    assert (o.simbolo, o.persona, o.codice, o.acquisito) == ("AAPL", "Newstead Jennifer", "S", False)
    assert o.ruolo == "SVP, GC and Government Affairs" and o.data == date(2026, 12, 8)
    assert o.azioni == Decimal(2398) and o.prezzo == Decimal("350.37") and o.dopo == Decimal(18006)
    assert o.piano_10b5_1 is True and o.depositato == date(2026, 12, 10)
    assert o.chiave.endswith(":0")


_F4 = """<?xml version="1.0"?>
<ownershipDocument><documentType>4</documentType>
<issuer><issuerTradingSymbol>xyz</issuerTradingSymbol></issuer>
<reportingOwner><reportingOwnerId><rptOwnerName>Rossi Mario</rptOwnerName></reportingOwnerId>
<reportingOwnerRelationship><isDirector>1</isDirector><isTenPercentOwner>1</isTenPercentOwner></reportingOwnerRelationship>
</reportingOwner>
<nonDerivativeTable>
<nonDerivativeTransaction><securityTitle><value>Common Stock</value></securityTitle>
<transactionDate><value>2026-12-01</value></transactionDate>
<transactionCoding><transactionCode>P</transactionCode></transactionCoding>
<transactionAmounts><transactionShares><value>1000</value></transactionShares>
<transactionPricePerShare><value>12.5</value></transactionPricePerShare>
<transactionAcquiredDisposedCode><value>A</value></transactionAcquiredDisposedCode></transactionAmounts>
<postTransactionAmounts><sharesOwnedFollowingTransaction><value>5000</value></sharesOwnedFollowingTransaction>
</postTransactionAmounts></nonDerivativeTransaction>
<nonDerivativeTransaction><securityTitle><value>Common Stock</value></securityTitle>
<transactionDate><value>2026-12-02</value></transactionDate>
<transactionCoding><transactionCode>F</transactionCode></transactionCoding>
<transactionAmounts><transactionShares><value>100</value></transactionShares>
<transactionAcquiredDisposedCode><value>D</value></transactionAcquiredDisposedCode></transactionAmounts>
</nonDerivativeTransaction>
<nonDerivativeHolding><securityTitle><value>Common Stock</value></securityTitle></nonDerivativeHolding>
</nonDerivativeTable>
<footnotes><footnote id="F1">Weighted average price.</footnote></footnotes>
</ownershipDocument>"""


def test_form4_purchase_director_owner_several_lines():
    ops = insider.parse_form4(_F4.encode(), "https://www.sec.gov/y/f.xml", None)
    assert [(o.codice, o.acquisito, o.chiave[-2:]) for o in ops] == [("P", True, ":0"), ("F", False, ":1")]
    assert ops[0].simbolo == "XYZ" and ops[0].ruolo == "consigliere, socio oltre 10%"
    assert ops[0].piano_10b5_1 is False and ops[1].prezzo is None


@pytest.mark.parametrize(("flag", "note", "piano"), [
    # the box of the form (since 2023) is what the filer states: it wins over a footnote that only names the rule
    ("<aff10b5One>0</aff10b5One>", "These sales were not made pursuant to a Rule 10b5-1 trading plan.", False),
    ("<aff10b5One>false</aff10b5One>", "The reporting person terminated a Rule 10b5-1 plan on May 1.", False),
    ("<aff10b5One>1</aff10b5One>", "Weighted average price.", True),
    # an older form without the box: the footnote, unless it says «not»
    ("", "Effected pursuant to a Rule 10b5-1 trading plan adopted on May 5, 2026.", True),
    ("", "These sales were not made pursuant to a Rule 10b5-1 trading plan.", False),
    ("", "Weighted average price.", False),
])
def test_form4_plan_from_the_box_then_the_footnote(flag, note, piano):
    raw = _F4.replace("<nonDerivativeTable>", f"{flag}<nonDerivativeTable>").replace("Weighted average price.", note)
    ops = insider.parse_form4(raw.encode(), "https://www.sec.gov/y/f.xml", None)
    assert [o.piano_10b5_1 for o in ops] == [piano, piano]


def test_form4_refuses_doctype_and_garbage():
    with pytest.raises(ValueError):
        insider.parse_form4(b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><ownershipDocument/>', "u", None)
    with pytest.raises(ValueError):
        insider.parse_form4(b"not xml", "u", None)


@pytest.mark.parametrize(("link", "raw"), [
    ("https://www.sec.gov/Archives/edgar/data/320193/000114036126047716/xslF345X06/form4.xml",
     "https://www.sec.gov/Archives/edgar/data/320193/000114036126047716/form4.xml"),
    ("https://www.sec.gov/Archives/edgar/data/1/0001/wf-form4_1.xml", "https://www.sec.gov/Archives/edgar/data/1/0001/wf-form4_1.xml"),
    ("https://www.sec.gov/Archives/edgar/data/1/0001/0001-index.htm", None),
])
def test_form4_raw_xml_link(link, raw):
    assert insider.xml_link(link) == raw


def test_insider_codes_described():
    assert insider.CODICI["P"].startswith("acquisto") and insider.CODICI["S"].startswith("vendita")


# --- legami (uso 8) -------------------------------------------------------------------------------------------------------
def test_annual_report_passages_about_links():
    text = "\n".join(["Item 1. Business. We design chips."] + ["Filler paragraph about nothing."] * 50 + [
        "We rely on Taiwan Semiconductor Manufacturing Company for wafers.",
        "Our largest customer, Dellmark Systems, accounted for 22% of revenue.",
        "We compete with Lattice Forge and Meridian Micro."])
    out = legami.passaggi(text)
    assert "Taiwan Semiconductor" in out and "Dellmark" in out and "Lattice Forge" in out
    assert "Filler" not in out and len(out) <= legami.MAX_TESTO


def test_links_answer_keeps_only_names_in_the_text():
    text = "We rely on Amkor Technology. Our customer is Corvane Cloud. We compete with Lattice Forge."
    r = legami.parse_answer(json.dumps({"fornitori": ["Amkor Technology", "Intel"], "clienti": ["Corvane Cloud"],
                                        "concorrenti": ["Lattice Forge", "lattice forge", ""]}), text)
    assert r == {"fornitore": ["Amkor Technology"], "cliente": ["Corvane Cloud"], "concorrente": ["Lattice Forge"]}
    with pytest.raises(ValueError):
        legami.parse_answer('{"fornitori": "x"}', text)


@pytest.mark.parametrize(("name", "norm"), [
    ("Taiwan Semiconductor Manufacturing Co., Ltd.", "taiwan semiconductor manufacturing"),
    ("Taiwan Semiconductor Manufacturing Company", "taiwan semiconductor manufacturing"),
    ("The Boeing Company", "boeing"), ("NVIDIA Corp", "nvidia"), ("Alphabet Inc.", "alphabet"),
])
def test_company_name_normalised(name, norm):
    assert legami.normalizza(name) == norm


def test_ticker_found_by_name():
    tickers = {"TSM": [1046179, "TAIWAN SEMICONDUCTOR MANUFACTURING CO LTD"], "NVDA": [1045810, "NVIDIA CORP"],
               "BA": [12927, "BOEING CO"]}
    idx = legami.indice_nomi(tickers)
    assert legami.ticker_di("Taiwan Semiconductor Manufacturing Company", idx) == "TSM"
    assert legami.ticker_di("Nvidia", idx) == "NVDA" and legami.ticker_di("Lattice Forge", idx) is None


def test_links_question():
    body = legami.request_body("gemma-4-12b-it", "NVDA", "We rely on TSMC.")
    assert "We rely on TSMC." in body["messages"][-1]["content"]
    assert set(body["response_format"]["json_schema"]["schema"]["required"]) == {"fornitori", "clienti", "concorrenti"}


def test_relations_from_the_news_titles():
    # news on AAPL naming TSM as supplier → TSM is AAPL's supplier; news on TSM naming AAPL as customer → same link
    rows = [("AAPL", [{"simbolo": "AAPL", "ruolo": "principale"}, {"simbolo": "TSM", "ruolo": "fornitore"}]),
            ("TSM", [{"simbolo": "TSM", "ruolo": "principale"}, {"simbolo": "AAPL", "ruolo": "cliente"}]),
            ("MSFT", [{"simbolo": "MSFT", "ruolo": "principale"}, {"simbolo": "AAPL", "ruolo": "concorrente"}]),
            ("AAPL", [{"simbolo": "AAPL", "ruolo": "principale"}, {"simbolo": "XOM", "ruolo": "citato"}])]
    got = legami.dalle_notizie("AAPL", rows)
    assert got == [{"legato": "TSM", "relazione": "fornitore", "volte": 2},
                   {"legato": "MSFT", "relazione": "concorrente", "volte": 1}]


# --- dati macro from FRED (the official value, read by code) -------------------------------------------------------------
@pytest.mark.parametrize(("title", "serie", "units"), [
    ("CPI m/m", "CPIAUCSL", "pch"), ("Core CPI m/m", "CPILFESL", "pch"), ("CPI y/y", "CPIAUCNS", "pc1"),
    ("PPI m/m", "PPIFIS", "pch"), ("Non-Farm Employment Change", "PAYEMS", "chg"),
    ("Unemployment Rate", "UNRATE", "lin"), ("Unemployment Claims", "ICSA", "lin"),
    ("Retail Sales m/m", "RSAFS", "pch"), ("Core Retail Sales m/m", "RSFSXMV", "pch"),
    ("Advance GDP q/q", "A191RL1Q225SBEA", "lin"), ("Core PCE Price Index m/m", "PCEPILFE", "pch"),
    ("Average Hourly Earnings m/m", "CES0500000003", "pch"),
])
def test_fred_series_of_an_event(title, serie, units):
    f = macro.fred_di({"title": title, "currency": "USD"})
    assert f is not None and (f.serie, f.units) == (serie, units)


def test_fred_not_for_eur_or_unmapped():
    assert macro.fred_di({"title": "CPI m/m", "currency": "EUR"}) is None
    assert macro.fred_di({"title": "Core PPI m/m", "currency": "USD"}) is None
    assert macro.fred_di({"title": "FOMC Statement", "currency": "USD"}) is None


@pytest.mark.parametrize(("title", "value", "consenso", "out"), [
    ("CPI m/m", Decimal("0.2681"), "0.3%", "0.3%"), ("Retail Sales m/m", Decimal("-0.04"), "0.0%", "0.0%"),
    ("CPI y/y", Decimal("3.4471"), "3.40%", "3.45%"),
    ("Non-Farm Employment Change", Decimal(64), "50K", "64K"),
    ("Unemployment Rate", Decimal("4.4"), "4.5%", "4.4%"), ("Unemployment Claims", Decimal(213000), "220K", "213K"),
    ("Advance GDP q/q", Decimal("2.8"), "2.5%", "2.8%"),
])
def test_fred_value_written_like_the_consensus(title, value, consenso, out):
    assert macro.formatta(macro.fred_di({"title": title, "currency": "USD"}), value, consenso) == out


@pytest.mark.parametrize(("title", "rispetto", "out"), [
    ("CPI m/m", "sopra", "rialzo"), ("CPI m/m", "sotto", "ribasso"), ("Retail Sales m/m", "in_linea", "nessuna"),
    ("Unemployment Rate", "sotto", "rialzo"), ("Unemployment Claims", "sopra", "ribasso"),
    ("Non-Farm Employment Change", "sopra", "rialzo"),
])
def test_rate_pressure_by_code(title, rispetto, out):
    assert macro.pressione(macro.fred_di({"title": title, "currency": "USD"}), rispetto) == out


def test_fred_fresh_only_after_the_release():
    t = datetime(2026, 12, 16, 13, 30, tzinfo=UTC)
    assert macro.aggiornata("2026-12-16 07:42:03-06", t)  # 13:42 UTC: after the release
    assert not macro.aggiornata("2026-12-10 07:42:03-06", t)
    assert not macro.aggiornata("garbage", t) and not macro.aggiornata(None, t)


def test_fred_reading_in_italian():
    ev = {"title": "Retail Sales m/m", "currency": "USD", "forecast": "0.0%", "previous": "0.2%"}
    line = macro.lettura_codice(ev, "0.4%", "sopra", "rialzo")
    assert "0.4%" in line and "0.0%" in line and "sopra" in line and "rialzo" in line


# real trial of 16/12: gemma wrote «invariati» for an ECB speech and an interview: no decision there
@pytest.mark.parametrize(("tipo", "kept"), [("comunicato", True), ("conferenza", True), ("discorso", False),
                                            ("intervista", False), ("verbale", False), ("testimonianza", False)])
def test_central_bank_decision_only_where_one_is_taken(tipo, kept):
    raw = json.dumps({"tono": "neutro", "decisione": "invariati", "cosa_cambia": "Nulla.", "novita": ""})
    assert banche.parse_answer(raw, tipo).decisione == ("invariati" if kept else None)


# real trial of 16/12 (REGN 10-K: no competitor found): the generic risk-factor paragraphs filled the extract before
# the ones naming companies
def test_passages_naming_companies_come_first():
    fluff = "We depend on third parties for the manufacturing of our products and we rely on suppliers. " * 6
    named = "Our product competes with Vabysmo, marketed by Roche Holding AG, and with Beovu (Novartis AG)."
    text = "\n".join([fluff] * 40 + [named, "Walmart Inc. accounted for 21% of our revenues."])
    out = legami.passaggi(text)
    assert named in out and "Walmart Inc." in out and len(out) <= legami.MAX_TESTO
    assert out.index(named) < out.index("Walmart")  # the document's order is kept


# --- the size of the tools' answers (review 16/12) ----------------------------------------------------------------------
def _doc(i: int, cosa: str = "x" * 600) -> dict:
    return {"banca": "fed", "tipo": "discorso", "titolo": f"Discorso {i}", "data": "2026-12-16T14:00:00+00:00",
            "tono": "neutro", "cosa_cambia": cosa, "link": f"https://www.federalreserve.gov/s/{i}.htm"}


def test_central_banks_answer_has_a_ceiling():
    from smtrading.informazioni import servizio

    few = [_doc(i, "breve") for i in range(5)]
    assert servizio.limita_documenti(few) == (few, False)
    many = [_doc(i) for i in range(60)]  # 30 days of Fed and ECB speeches
    kept, cut = servizio.limita_documenti(many)
    assert cut and kept == many[:len(kept)] and 0 < len(kept) <= servizio.MAX_DOC_BANCHE
    assert len(json.dumps(kept, ensure_ascii=False)) <= servizio.MAX_BYTES_BANCHE
    one_huge = [_doc(0, "y" * 50_000)]
    assert servizio.limita_documenti(one_huge) == (one_huge, False)  # never an empty list for one long document


def _grave(sym: str, legato: str, news: int) -> dict:
    return {"simbolo": sym, "legato": legato, "relazione": "fornitore",
            "notizia": {"id": f"smt:{news}", "headline": f"h{news}"}}


def test_grave_news_on_links_once_each_and_capped_per_title():
    from smtrading.informazioni import servizio

    items = [_grave("AAPL", "TSM", 1), _grave("NVDA", "TSM", 1), _grave("AMD", "TSM", 1)]
    out, cut = servizio.unisci_gravi(items)
    assert not cut and len(out) == 1  # the same news on TSM touches three titles: shown once
    assert out[0]["simbolo"] == "AAPL" and out[0]["anche"] == [
        {"simbolo": "NVDA", "legato": "TSM", "relazione": "fornitore"},
        {"simbolo": "AMD", "legato": "TSM", "relazione": "fornitore"}]
    per = servizio.MAX_GRAVI_PER_TITOLO
    out, cut = servizio.unisci_gravi([_grave("AAPL", "TSM", n) for n in range(per + 4)])
    assert cut and len(out) == per and "anche" not in out[0]
    many = [_grave(f"S{s}", "TSM", s * 100 + n) for s in range(40) for n in range(per)]
    out, cut = servizio.unisci_gravi(many)
    assert cut and len(out) == servizio.MAX_GRAVI_TOTALE
