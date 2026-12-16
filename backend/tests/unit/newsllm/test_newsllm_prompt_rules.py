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


def test_body_has_free_symbol_schema_and_twelve_examples():
    body = prompt.request_body("qwen3-4b-instruct-2507", "Tesla Falls 3% as BNP Paribas Downgrades", ["BNP.PA"])
    assert body["model"] == "qwen3-4b-instruct-2507"
    assert body["temperature"] == 0
    msgs = body["messages"]
    assert len(msgs) == 28 and msgs[0]["role"] == "system"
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
    # an analyst's rating: the subject is the rated company, never the bank giving the rating (tagged by the source)
    i = next(i for i, m in enumerate(msgs) if m["role"] == "user" and "Barclays cuts Ford" in m["content"])
    assert "Etichette della fonte: BARC.L" in msgs[i]["content"]
    assert json.loads(msgs[i + 1]["content"])["simbolo"] == "F"
    assert json.loads(msgs[i + 1]["content"])["grave_negativa"] is True
    # the same bank cutting only the price target: same subject, not grave
    j = next(i for i, m in enumerate(msgs) if m["role"] == "user" and "Barclays cuts Ford price target" in m["content"])
    barclays = json.loads(msgs[j + 1]["content"])
    assert barclays["titoli"] == [{"simbolo": "F", "ruolo": "principale", "direzione": "negativa"}]
    assert {k: v for k, v in barclays.items() if k not in ("riassunto", "titoli")} | {"motivo": ""} == {
        "motivo": "", "simbolo": "F", "tipo": "giudizio_analisti", "direzione": "negativa", "grave_negativa": False,
        "importanza": 2}
    assert "mai la banca" in msgs[0]["content"]
    assert prompt.PROMPT_VERSION == "r3-arricchito-1"
    assert prompt.request_body("m", "t", [])["messages"][-1]["content"].endswith("Etichette della fonte: nessuna")


def test_r3_schema_asks_riassunto_and_titoli_and_every_example_parses():
    body = prompt.request_body("m", "Apple buys a supplier", ["AAPL"])
    schema = body["response_format"]["json_schema"]["schema"]
    assert {"riassunto", "titoli"} <= set(schema["required"])
    item = schema["properties"]["titoli"]["items"]
    assert item["properties"]["ruolo"]["enum"] == list(prompt.RUOLI)
    assert prompt.RUOLI == ("principale", "concorrente", "fornitore", "cliente", "acquirente", "acquisito", "citato")
    assert body["max_tokens"] == prompt.MAX_TOKENS >= 400
    for m in body["messages"]:
        if m["role"] == "assistant":
            card = prompt.parse_answer(m["content"])
            assert card.riassunto and len(card.riassunto) <= prompt.RIASSUNTO_MAX
    assert "riassunto" in body["messages"][0]["content"] and "titoli" in body["messages"][0]["content"]


def test_text_goes_in_the_question_only_when_given():
    with_text = prompt.request_body("m", "Tesla cuts outlook", ["TSLA"], "Tesla lowered its delivery outlook.")
    assert with_text["messages"][-1]["content"] == ("Titolo: Tesla cuts outlook\nEtichette della fonte: TSLA\n"
                                                   "Testo: Tesla lowered its delivery outlook.")
    assert "Testo:" not in prompt.request_body("m", "Tesla cuts outlook", ["TSLA"])["messages"][-1]["content"]


def test_parse_riassunto_cut_and_titoli_cleaned():
    raw = {"motivo": "m", "riassunto": "  Apple   compra " + "x" * 300, "simbolo": "AAPL",
           "titoli": [{"simbolo": "aapl", "ruolo": "acquirente", "direzione": "positiva"},
                      {"simbolo": "SWKS", "ruolo": "boh", "direzione": "negativa"},
                      {"simbolo": "QRVO", "ruolo": "acquisito", "direzione": "positiva"},
                      {"simbolo": "QRVO", "ruolo": "citato", "direzione": "neutra"},
                      {"simbolo": "", "ruolo": "citato", "direzione": "neutra"},
                      "x"],
           "tipo": "acquisizione_fusione", "direzione": "positiva", "grave_negativa": False, "importanza": 3}
    card = prompt.parse_answer(json.dumps(raw))
    assert card.riassunto.startswith("Apple compra x") and len(card.riassunto) == prompt.RIASSUNTO_MAX == 200
    assert card.titoli == (prompt.Titolo("AAPL", "acquirente", "positiva"),
                           prompt.Titolo("QRVO", "acquisito", "positiva"))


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


def test_rule_grave_legal_keywords_need_a_negative_reading():
    """Fraud, probe, investigation… count only when the model read the news as negative: «Coinbase Participates in
    Collaborative Anti-Fraud Sprint with UK Law Enforcement» (neutra) is not a grave news on COIN. The analyst's and
    the capital's keywords stay as they are (a downgrade read as neutra is still grave)."""
    coinbase = ("Coinbase Participates in Collaborative Anti-Fraud Sprint with UK Law Enforcement and Financial "
                "Institutions")
    for d in ("neutra", "positiva"):
        assert not rules.rule_grave(coinbase, card(direzione=d, tipo="legale_regolatorio"), "COIN"), d
        assert not rules.rule_grave("SEC opens fraud probe into Acme", card(direzione=d), "ACME"), d
        assert not rules.rule_grave("Consob apre un'indagine su Bialetti", card(direzione=d), "BIA.MI"), d
    assert rules.rule_grave("SEC opens fraud probe into Acme", card(direzione="negativa"), None)
    assert rules.rule_grave("Consob apre un'indagine su Bialetti", card(direzione="negativa"), None)
    assert rules.rule_grave("Former CFO charged", card(direzione="negativa"), None)
    assert rules.rule_grave("Williams Trading Downgrades Deckers Outdoor to Hold", card(direzione="neutra"), "DECK")
    assert rules.rule_grave("Consob apre un'indagine, sospesa la quotazione di Bialetti", card(), "BIA.MI")
    assert rules.rule_grave("Moderna announces public offering", card(direzione="neutra"), "MRNA")
    # live round of 09/12: caught only by the model's flag
    assert rules.rule_grave("BofA lowers Renault to Sell on structural earnings decline", card(), "RNO.PA")


def test_rule_grave_soft_keyword_in_a_commentators_quote_is_not_grave():
    """Live round of 09/12 10:30: a pundit's opinion quoted in the headline («…, Warns M.G. Siegler.») is not a
    company event — the soft words do not count when the warning is attributed to a commentator after a quote. A
    warning by the company, a rating bank's warning on the stock, a plunge stay grave; hard and legal keywords too."""
    neg = card(direzione="negativa", tipo="altro")
    for title in ("Google Is \u201cNot Monetizing Those Searches\u201d Like Web Searches, Warns M.G. Siegler.",
                  "Google Is \"Not Monetizing Those Searches\" Like Web Searches, Warns M.G. Siegler",
                  "AI spending is a bubble \u2014 warns Michael Burry",
                  "\u201cThe stock will plunge,\u201d says Jim Cramer",
                  "\"Tesla is in a brutal spot\", warns analyst Dan Ives"):
        assert not rules.rule_grave(title, neg, "GOOGL"), title
    for title in ("BNP Paribas Sends Brutal Warning on Tesla Stock", "XYZ warns of lower profit",
                  "Company issues profit warning", "Tesla plunges 8% after recall",
                  "Acme cuts jobs, warns of weaker demand", "Acme Cuts Jobs, Warns Of Weaker Demand",
                  "Acme Slashes Jobs, Warns Investors", "Acme slashes jobs, warns CEO", "Acme warns, shares tumble",
                  "Acme Is Bankrupt, Warns M.G. Siegler", "SEC opens fraud probe into Acme, warns investor group"):
        assert rules.rule_grave(title, neg, "TSLA"), title



def test_rule_grave_quoted_statement_credited_mid_headline_is_not_grave():
    """Live round of 09/12 11:00-12:40: a commentator's quote credited mid-headline («“…,” Says Top VC Steve
    Jurvetson.») followed by another sentence: the soft words anywhere in that headline («That’s a Warning») do not
    count. Hard and legal keywords still do."""
    neg = card(direzione="negativa", tipo="management")
    for title in (("Waymo\u2019s Sensor Stack Is \u201can Albatross,\u201d Says Top VC Steve Jurvetson. "
                   "That\u2019s a Warning"),
                  "\u201cThe Stock Will Plunge,\u201d Warns Investor Michael Burry. Here\u2019s Why",
                  "Tesla Is \"in a Brutal Spot\" \u2014 Says Analyst Dan Ives, Shares Tumble"):
        assert not rules.rule_grave(title, neg, "GOOGL"), title
    for title in ("\u201cWe Are Bankrupt,\u201d Says Acme CEO John Doe. That\u2019s a Warning",
                  "\u201cIt\u2019s a fraud,\u201d Says Short Seller Carson Block. Acme Shares Plunge",
                  "Acme Warns of Weak Demand, Shares Plunge",
                  "\u201cDemand is weak\u201d: Acme Warns of Lower Profit"):
        assert rules.rule_grave(title, neg, "ACME"), title


def test_rule_grave_capital_tipo_needs_a_capital_or_dividend_event():
    """Live round of 09/12: «Oracle Stock Is Down 55% in a Year, Pushing Its Dividend Yield to 2%» (capitale_dividendi,
    negativa, verified ORCL) was grave by rule only: a yield rising because the price fell is not a capital event.
    The capital/dividend tipo counts without a hard keyword only with an event word in the headline; the guidance
    and legal tipi are unchanged."""
    cap = card(direzione="negativa", tipo="capitale_dividendi")
    assert not rules.rule_grave("Oracle Stock Is Down 55% in a Year, Pushing Its Dividend Yield to 2%", cap, "ORCL")
    assert not rules.rule_grave("Acme declares quarterly dividend of $0.25", cap, "ACME")
    for title in ("Acme suspends dividend", "Acme cuts dividend by 50%", "Acme Slashes Quarterly Dividend",
                  "Acme omits dividend", "Acme announces dividend cut", "Acme reduces its dividend",
                  "Acme prices $500 million offering", "Acme halts share buyback", "Acme pauses buyback program",
                  "Saipem annuncia aumento di capitale da 1 miliardo", "Eni, taglio del dividendo",
                  "Acme, sospensione del dividendo", "Acme taglia il dividendo"):
        assert rules.rule_grave(title, cap, "ACME"), title
    # the other grave tipi on a verified symbol: unchanged
    assert rules.rule_grave("Moody\u2019s revises Stellantis outlook to negative on cash burn and margin risks",
                            card(direzione="negativa", tipo="legale_regolatorio", grave=True), "STLA")
    assert rules.rule_grave("Aon updates full-year outlook", card(direzione="negativa", tipo="stime_guidance"), "AON")


def test_rule_grave_live_round_graves_stay_grave():
    neg = card(direzione="negativa", tipo="legale_regolatorio")
    assert rules.rule_grave("NVIDIA Files Form NT 10-Q Disclosing Material Weaknesses in Financial Reporting", neg,
                            "NVDA")
    assert rules.rule_grave("JPMorgan Chase Investigates Alleged Dark Web Data Leak", neg, "JPM")
    assert rules.rule_grave("Truist Securities Downgrades Motorola Solutions to Hold",
                            card(direzione="negativa", tipo="giudizio_analisti"), "MSI")
    assert rules.rule_grave("Acme suspends dividend", card(direzione="negativa"), None)

def test_rule_grave_hyphenated_compound_is_not_the_keyword():
    """«Anti-Fraud», «anti-investigation»: a compound, not the word (even when read as negative)."""
    for title in ("Acme launches Anti-Fraud tool for banks", "Acme wins anti-fraud contract",
                  "Acme backs anti-probe bill"):
        assert not rules.rule_grave(title, card(direzione="negativa", tipo="prodotto_contratto"), None), title
    assert rules.rule_grave("Anti-fraud unit charges Acme with fraud", card(direzione="negativa"), None)


RATING_CASES = [
    # (title, symbol, name, the symbol is the rating firm)
    ("BNP Paribas cuts Tesla to Underperform after SpaceX merger talks end", "BNP.PA", "BNP Paribas SA", True),
    ("BNP Paribas Sends Brutal Warning on Tesla Stock", "BNP.PA", "BNP Paribas SA", True),
    ("Tesla Falls 3% as BNP Paribas Downgrades on SpaceX Merger Collapse", "BNP.PA", "BNP Paribas SA", True),
    ("BNP Paribas Adjusts TransDigm Group Price Target to $1,500 From $1,600", "BNP.PA", "BNP Paribas SA", True),
    ("Morgan Stanley downgrades Nike to Underweight", "MS", "Morgan Stanley", True),
    ("MS initiates Nike at Equal-Weight", "MS", None, True),
    ("Tesla Falls 3% as BNP Paribas Downgrades on SpaceX Merger Collapse", "TSLA", "Tesla, Inc.", False),
    ("BNP Paribas cuts Tesla to Underperform", "TSLA", "Tesla, Inc.", False),
    ("BNP Paribas Adjusts TransDigm Group Price Target to $1,500", "TDG", "TransDigm Group Incorporated", False),
    ("Williams Trading Downgrades Deckers Outdoor to Hold", "DECK", "Deckers Outdoor Corporation", False),
    ("Morgan Stanley downgrades Nike to Underweight", "NKE", "NIKE, Inc.", False),
    ("BNP Paribas profit rises on trading", "BNP.PA", "BNP Paribas SA", False),
    ("Intel raises full-year guidance", "INTC", "Intel Corporation", False),  # a company's own figures
    ("Tesla Stock Falls After Downgrade", "TSLA", "Tesla, Inc.", False),
    ("Wells Fargo Initiates Coverage of FedEx Freight", "WFC", "Wells Fargo & Company", True),
    ("KeyBanc Maintains Buy Rating on Arista Networks", "KEY", "KeyCorp", False),  # «KeyBanc» is not «KeyCorp»
    # the rated company followed by a second verb is not the firm
    ("KeyBanc Maintains Buy Rating on Arista Networks and Sets Price Target at $250", "ANET", "Arista Networks Inc",
     False),
    ("Citi Adjusts Price Target on Nike, Raises Rating to Buy", "NKE", "NIKE, Inc.", False),
    # a company's own news with a verb that can be an analyst's (seen on the tags of the last 14 days)
    ("Abbott Initiates VOYAGER Clinical Trial for TAVI System", "ABT", "Abbott Laboratories", False),
    ("Vistra Maintains Growth Outlook Amid Market Volatility", "VST", "Vistra Corp.", False),
    ("Nokia Factory Upgrade Could Be A Big Moment For Nokian Tyres Stock", "NOKIA.HE", "Nokia Oyj", False),
    ("Strategy Resumes Bitcoin Accumulation After 10-Week Hiatus", "MSTR", "Strategy Inc", False),
    ("BP & Iberdrola Start a 25-MW Green Hydrogen Plant in Spain", "IBE.MC", "Iberdrola, S.A.", False),
]


@pytest.mark.parametrize(("title", "symbol", "name", "firm"), RATING_CASES)
def test_rating_subject_only_when_the_symbol_gives_the_rating(title, symbol, name, firm):
    subject = rules.rating_subject(title, symbol, name)
    assert (subject is not None) is firm
    if firm:
        assert subject and not rules.cited(subject, symbol, name)


def test_pick_subject_prefers_a_tag_then_a_unique_catalog_company():
    subject = rules.rating_subject("BNP Paribas cuts Tesla to Underperform after SpaceX merger talks end", "BNP.PA",
                                   "BNP Paribas SA")
    catalog = {"TSLA": "Tesla, Inc.", "TSLT": "T-Rex 2X Long Tesla Daily Target ETF", "BNP.PA": "BNP Paribas SA",
               "ESE.PA": "BNP Paribas Easy S&P 500 UCITS ETF EUR C"}
    assert rules.pick_subject(subject, {}, catalog, firm="BNP.PA") == "TSLA"
    assert rules.pick_subject(subject, {"TSLA.DE": "Tesla Inc"}, catalog, firm="BNP.PA") == "TSLA.DE"
    # no company named after the verb, or two equally good: unverified (no alert)
    assert rules.pick_subject("Brutal Warning on Some Stock", {}, catalog, firm="BNP.PA") is None
    two = {"TSLA": "Tesla, Inc.", "TSLX": "Tesla"}
    assert rules.pick_subject(subject, {}, two, firm="BNP.PA") is None
    assert rules.pick_subject(subject, {}, {"BNP.PA": "BNP Paribas SA"}, firm="BNP.PA") is None
    words = rules.name_words(subject)
    assert "tesla" in words and "underperform" not in words and "bnp" not in words


def test_verify_free_symbol_beats_wrong_tag():
    title = "Tesla Falls 3% as BNP Paribas Downgrades on SpaceX Merger Collapse"
    assert rules.verify_symbol("TSLA", ["BNP.PA"], title, {"TSLA": "Tesla, Inc."}) == "TSLA"
    assert rules.verify_symbol("BNP.PA", ["BNP.PA"], "BNP Paribas profit rises", {"BNP.PA": "BNP Paribas SA"}) == "BNP.PA"


def test_verify_rejects_invented_ticker_not_cited():
    title = "Ducommun: 3 Key Takeaways for Long-Term Investors"
    assert rules.verify_symbol("DUK", ["AIR.PA"], title, {"DUK": "Duke Energy Corporation"}) is None


def test_verify_keeps_mi_suffix():
    assert rules.verify_symbol("STLA", ["STLA.MI"], "Stellantis taglia le stime",
                               {"STLA.MI": "Stellantis N.V."}) == "STLA.MI"
    assert rules.verify_symbol("ISP", [], "Intesa Sanpaolo, utile record", {"ISP.MI": "Intesa Sanpaolo"}) == "ISP.MI"


def test_verify_a_tag_alone_is_not_enough():
    """Live round of 09/12: the model kept a wrong source tag («Ducommun…» tagged AIR.PA, «NICE…» tagged A2A.MI). A
    tag verifies only when the headline names the company too (its name, a distinctive first word, its ticker)."""
    assert rules.verify_symbol("AIR.PA", ["AIR.PA"], "Ducommun: 3 Key Takeaways for Long-Term Investors",
                               {"AIR.PA": "Airbus SE"}) is None
    assert rules.verify_symbol("A2A.MI", ["A2A.MI"],
                               "Should Customer AI Rollout Require Action From NICE (TASE:NICE) Investors?",
                               {"A2A.MI": "A2A S.p.A."}) is None
    assert rules.verify_symbol("DIA", ["DIA"], "My Market Outlook For 2027: More Bearish Than Most",
                               {"DIA": "State Street SPDR Dow Jones Industrial Average ETF Trust"}) is None
    # named: by the whole name, the first word, the ticker; a tag not in the catalog by its ticker only
    assert rules.verify_symbol("DECK", ["DECK"], "Williams Trading Downgrades Deckers Outdoor to Hold",
                               {"DECK": "Deckers Outdoor Corporation"}) == "DECK"
    assert rules.verify_symbol("DASH", ["DASH"], "DoorDash Director Files Intent to Sell Shares",
                               {"DASH": "DoorDash, Inc."}) == "DASH"
    assert rules.verify_symbol("CSX", ["CSX"], "Jefferies Downgrades CSX to Hold", {}) == "CSX"
    assert rules.verify_symbol("AIR.PA", ["AIR.PA"], "Airbus deliveries beat forecasts", {}) is None
    assert rules.verify_symbol("A2A", ["A2A.MI"], "A2A, utile in crescita", {"A2A.MI": "A2A S.p.A."}) == "A2A.MI"
    # the name written with its punctuation, or its first two words («Capital One»: «capital» alone is generic)
    assert rules.verify_symbol("SPGI", ["SPGI"], "RBC Raises Price Target on S&P Global to $562",
                               {"SPGI": "S&P Global Inc."}) == "SPGI"
    assert rules.verify_symbol("COF", ["COF"], "Capital One Announces Over $12 Million in Grants",
                               {"COF": "Capital One Financial Corporation"}) == "COF"
    # a few well-known brands that are not the listed company's name (14 days of tagged headlines)
    for sym, name, title in (("GOOGL", "Alphabet Inc.", "Google Is Planning Its Next Big Move for Search"),
                             ("G.MI", "Assicurazioni Generali S.p.A.", "Generali 9-month profit tops estimates"),
                             ("MC.PA", "LVMH Moët Hennessy - Louis Vuitton", "Louis Vuitton’s incoming CEO faces a race"),
                             ("LLY", "Eli Lilly and Company", "Lilly Presents New Hematology Data"),
                             ("AMZN", "Amazon.com, Inc.", "AWS Expands AI Partnerships with OpenAI"),
                             ("BMPS.MI", "Banca Monte dei Paschi di Siena S.p.A.",
                              "Intesa launches tender offer for Monte dei Paschi")):
        assert rules.verify_symbol(sym, [sym], title, {sym: name}) == sym, sym
    assert rules.verify_symbol("GOOGL", ["GOOGL"], "2 AI Infrastructure Stocks That Could Help Make You a Fortune",
                               {"GOOGL": "Alphabet Inc."}) is None
    assert rules.verify_symbol("COF", ["COF"], "Capital markets slow down in December",
                               {"COF": "Capital One Financial Corporation"}) is None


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


# the real Italian account's universe (decision 506), with the catalog's names, and how headlines name them
ITALIAN_NAMES = (
    ("CPR.MI", "Davide Campari-Milano N.V.",
     "Campari Shares Fall After Company Warns U.S. Sales Squeezed by Competition, Supply Issues"),
    ("STLAM.MI", "Stellantis N.V.", "Stellantis recalls 300,000 vehicles"),
    ("BMPS.MI", "Banca Monte dei Paschi di Siena S.p.A.", "Monte dei Paschi board approves the plan"),
    ("BMPS.MI", "Banca Monte dei Paschi di Siena S.p.A.", "MPS shares slide after Consob probe"),
    ("MB.MI", "Mediobanca Banca di Credito Finanziario S.p.A.", "Mediobanca profit beats estimates"),
    ("BAMI.MI", "Banco BPM S.p.A.", "Banco BPM, utile in crescita"),
    ("BAMI.MI", "Banco BPM S.p.A.", "BPM shares jump on merger talk"),
    ("G.MI", "Assicurazioni Generali S.p.A.", "Generali 9-month profit tops estimates"),
    ("LDO.MI", "Leonardo S.p.a.", "Leonardo wins helicopter contract"),
    ("PRY.MI", "Prysmian S.p.A.", "Prysmian raises guidance"),
    ("MONC.MI", "Moncler S.p.A.", "Moncler shares slide to near three-week low after Morgan Stanley downgrade"),
    ("TEN.MI", "Tenaris S.A.", "Tenaris cuts outlook on weak demand"),
    ("PIRC.MI", "Pirelli & C. S.p.A.", "Pirelli board meets on Sinochem"),
    ("NEXI.MI", "Nexi S.p.A.", "Nexi shares fall on buyback pause"),
    ("AMP.MI", "Amplifon S.p.A.", "Amplifon cuts 2026 guidance"),
    ("INW.MI", "Infrastrutture Wireless Italiane S.p.A.", "Inwit shares drop after guidance cut"),
    ("STMMI.MI", "STMicroelectronics N.V.", "STMicroelectronics cuts revenue outlook"),
    ("STMMI.MI", "STMicroelectronics N.V.", "STMicro shares tumble on weak auto demand"),
    ("SPM.MI", "Saipem SpA", "Saipem annuncia aumento di capitale da 1 miliardo"),
    ("IG.MI", "Italgas S.p.A.", "Italgas completes 2i Rete Gas deal"),
    ("AZM.MI", "Azimut Holding S.p.A.", "Azimut net inflows rise"),
    ("UNI.MI", "Unipol Assicurazioni S.p.A.", "Unipol profit rises"),
    ("IP.MI", "Interpump Group S.p.A.", "Interpump lowers guidance"),
    ("BC.MI", "Brunello Cucinelli S.p.A.", "Brunello Cucinelli shares fall after short seller report"),
    ("BC.MI", "Brunello Cucinelli S.p.A.", "Cucinelli revenue grows 10%"),
    ("DIA.MI", "DiaSorin S.p.A.", "DiaSorin cuts guidance"),
    ("IVG.MI", "Iveco Group N.V.", "Iveco Group agrees to Tata Motors bid"),
    ("TRN.MI", "Terna S.p.A.", "Terna boosts investment plan"),
    ("SRG.MI", "Snam S.p.A.", "Snam sells bonds"),
    ("PST.MI", "Poste Italiane S.p.A.", "Poste Italiane raises stake in TIM"),
    ("PST.MI", "Poste Italiane S.p.A.", "Poste raises dividend"),
    ("FBK.MI", "FinecoBank Banca Fineco S.p.A.", "FinecoBank net sales rise"),
    ("FBK.MI", "FinecoBank Banca Fineco S.p.A.", "Fineco shares fall after results"),
    ("BMED.MI", "Banca Mediolanum S.p.A.", "Banca Mediolanum inflows slow"),
    ("BMED.MI", "Banca Mediolanum S.p.A.", "Mediolanum shares drop"),
    ("HER.MI", "Hera S.p.A.", "Hera profit grows"),
    ("A2A.MI", "A2A S.p.A.", "A2A, utile in crescita"),
    ("ERG.MI", "ERG S.p.A.", "ERG sells wind assets"),
    ("ENEL.MI", "Enel SpA", "Enel cuts capex plan"),
    ("ENI.MI", "Eni S.p.A.", "Eni sells stake in Plenitude"),
    ("ISP.MI", "Intesa Sanpaolo", "Intesa Sanpaolo, utile record"),
    ("ISP.MI", "Intesa Sanpaolo", "Intesa launches tender offer"),
    ("UCG.MI", "UniCredit S.p.A.", "UniCredit raises stake in Commerzbank"),
    ("BPE.MI", "BPER Banca SpA", "BPER completes Pop Sondrio deal"),
)


@pytest.mark.parametrize(("symbol", "name", "title"), ITALIAN_NAMES)
def test_verify_italian_names_as_headlines_write_them(symbol, name, title):
    """Live round of 09/12 13:00: «Campari Shares Fall…» (model and tag CPR.MI) lost its symbol, the catalog's name
    being «Davide Campari-Milano N.V.». Every title of the real Italian account is cited by its usual name."""
    base = symbol.split(".")[0]
    assert rules.verify_symbol(symbol, [symbol], title, {symbol: name}) == symbol
    assert rules.verify_symbol(base, [], title, {symbol: name}) == symbol


def test_italian_aliases_do_not_cite_other_companies():
    # an alias is the Italian listing's: a US listing with the same base ticker is not cited by it
    assert not rules.cited("Cucinelli revenue grows 10%", "BC", "Brunswick Corporation")
    assert not rules.cited("Fineco shares fall after results", "FBK", "FB Financial Corporation")
    # «Banca Generali» is not cited by «Generali» alone, nor Banca Mediolanum by «Banca» alone
    assert rules.verify_symbol("BGN.MI", ["BGN.MI"], "Generali 9-month profit tops estimates",
                               {"BGN.MI": "Banca Generali S.p.A."}) is None
    assert rules.verify_symbol("BMED.MI", ["BMED.MI"], "Banca shares fall",
                               {"BMED.MI": "Banca Mediolanum S.p.A."}) is None


# live round of 09/12 13:00-14:00: grave by the model only, on opinion and valuation pieces
OPINION_PIECES = (
    "Iveco Group (BIT:IVG) Could Be 22% Below Fair Value After Tata Motors Bid",
    "Amplifon’s Big Bet Has Investors Hearing Alarm Bells",
    "Did Flat Quarterly Revenue Just Shift Moncler's (BIT:MONC) Investment Narrative?",
    "Is Campari Undervalued After Its Share Price Slide?",
    "Prysmian Looks Overvalued After the Rally",
    "Here's Why Stellantis Stock Could Keep Falling",
    "Should You Buy Nexi Stock Right Now",
    "Why Tesla Stock Is Down Today",
    "What Leonardo's Order Book Means for Investors",
)
# grave events: never an opinion piece
GRAVE_EVENTS = (
    "Moncler shares slide to near three-week low after Morgan Stanley downgrade",
    "Meta Platforms Loses EU Court Challenge to Ban on Behavioral Advertising",
    "EU sues IBM over airport border delays",
    "Campari Shares Fall After Company Warns U.S. Sales Squeezed by Competition, Supply Issues",
    "Truist Securities Downgrades Motorola Solutions to Hold",
    "BNP Paribas cuts Tesla to Underperform after SpaceX merger talks end",
    "Stellantis taglia le stime 2026, il titolo crolla in Borsa",
    "Consob apre un'indagine su Bialetti, sospesa la quotazione",
    "NVIDIA Files Form NT 10-Q Disclosing Material Weaknesses in Financial Reporting",
    # an opinion's shape with a hard or legal keyword: the keyword wins
    "Why Moncler Stock Is Down Today After a Downgrade",
    "Is Amplifon Under Investigation by Consob?",
    "Could Iveco Face a Rights Issue?",
)


@pytest.mark.parametrize("title", OPINION_PIECES)
def test_opinion_piece_drops_the_models_grave(title):
    assert rules.opinion_piece(title)
    assert not rules.final_grave(title, grave_modello=True, grave_regola=False)
    # the rule's own grave stays
    assert rules.final_grave(title, grave_modello=True, grave_regola=True)
    assert rules.final_grave(title, grave_modello=False, grave_regola=True)


@pytest.mark.parametrize("title", GRAVE_EVENTS)
def test_grave_events_are_not_opinion_pieces(title):
    assert not rules.opinion_piece(title)
    assert rules.final_grave(title, grave_modello=True, grave_regola=False)
    assert not rules.final_grave(title, grave_modello=False, grave_regola=False)


def test_rule_grave_tipo_alone_does_not_count_on_an_opinion_piece():
    """Live round of 09/12: «Did Flat Quarterly Revenue Just Shift Moncler's (BIT:MONC) Investment Narrative?» read
    as stime_guidance, negativa, on a verified MONC.MI — grave by the rule's tipo path, without a keyword."""
    neg = card(direzione="negativa", tipo="stime_guidance", grave=True)
    narrative = "Did Flat Quarterly Revenue Just Shift Moncler's (BIT:MONC) Investment Narrative?"
    assert not rules.rule_grave(narrative, neg, "MONC.MI")
    assert not rules.final_grave(narrative, grave_modello=True,
                                 grave_regola=rules.rule_grave(narrative, neg, "MONC.MI"))
    # the keywords still count on an opinion's shape; the tipo path on an event too
    assert rules.rule_grave("Why Moncler Stock Is Down Today After a Downgrade", neg, "MONC.MI")
    assert rules.rule_grave("Moncler sees lower 2027 margins as European demand weakens", neg, "MONC.MI")
    # a quarter's figures are not a forecast (gold set of 11/12): the guidance tipo alone does not count, the model's
    # own flag still does
    flat = "Moncler Group’s Q3 revenue flat as European demand weakens"
    assert not rules.rule_grave(flat, neg, "MONC.MI")
    assert rules.final_grave(flat, grave_modello=True, grave_regola=False)


def test_verify_titoli_keeps_verified_drops_and_counts_the_rest():
    from smtrading.newsllm.prompt import Titolo

    catalog = {"NVDA": "NVIDIA Corporation", "MSFT": "Microsoft Corporation", "AMD": "Advanced Micro Devices, Inc.",
               "INTC": "Intel Corporation"}
    title = "Nvidia wins Microsoft data center chip order"
    text = title + " AMD had bid for the same order."
    titoli = (Titolo("NVDA", "principale", "positiva"), Titolo("MSFT", "cliente", "neutra"),
              Titolo("AMD", "concorrente", "negativa"), Titolo("INTC", "citato", "neutra"),
              Titolo("ZZZZ", "citato", "neutra"), Titolo("MSFT", "principale", "neutra"))
    out, dropped = rules.verify_titoli(titoli, "NVDA", "positiva", "NVDA", [], text, catalog)
    assert out == [{"simbolo": "NVDA", "ruolo": "principale", "direzione": "positiva"},
                   {"simbolo": "MSFT", "ruolo": "cliente", "direzione": "neutra"},
                   {"simbolo": "AMD", "ruolo": "concorrente", "direzione": "negativa"}]
    assert dropped == 2  # INTC not cited, ZZZZ not in the catalog
    # no verified principale: a secondary never takes the principale's role
    out, dropped = rules.verify_titoli((Titolo("NVDA", "principale", "neutra"), Titolo("MSFT", "principale", "neutra")),
                                       None, "neutra", "NVDA", [], "Microsoft news", catalog)
    assert out == [{"simbolo": "MSFT", "ruolo": "citato", "direzione": "neutra"}] and dropped == 0


# -- E9: Chinese ideographs inside the Italian text (seen 13/12: «Un漏洞 su Coinbase») ------------------------------

def test_has_cjk():
    from smtrading.newsllm.prompt import has_cjk
    assert has_cjk("Un漏洞 su Coinbase")
    assert has_cjk("Coinbase贡献x402支付协议，属技术合作公告。")
    assert has_cjk("prezzi データ")  # kana too
    assert not has_cjk("Più società: perché è già così — «città» 3,5% €")
    assert not has_cjk("") and not has_cjk(None)


def test_foreign_card_and_italian_reminder():
    import json

    from smtrading.newsllm.prompt import ITALIAN_ONLY, foreign, parse_answer, request_body
    raw = {"motivo": "Vulnerabilità", "riassunto": "Un漏洞 su Coinbase", "simbolo": "COIN", "titoli": [],
           "tipo": "altro", "direzione": "negativa", "grave_negativa": True, "importanza": 3}
    assert foreign(parse_answer(json.dumps(raw)))
    assert foreign(parse_answer(json.dumps({**raw, "riassunto": "ok", "motivo": "potere di定价"})))
    assert not foreign(parse_answer(json.dumps({**raw, "riassunto": "Una falla su Coinbase"})))
    body = request_body("m", "Coinbase hack", ["COIN"], italian_only=True)
    assert body["messages"][-1]["content"].endswith(ITALIAN_ONLY)
    assert ITALIAN_ONLY not in request_body("m", "Coinbase hack", ["COIN"])["messages"][-1]["content"]
