"""Code-side errors found against the blind gold set of 11/12 (200 labelled news, `banco/notizie_oro.json`): the
symbol check losing a grave news item's company or accepting a wrong provider tag, and the keyword rule's false
alarms. The headlines are the real ones (the news id in the comment)."""

import pytest

from smtrading.newsllm import rules
from smtrading.newsllm.prompt import Card


def card(**kw) -> Card:
    base = {"motivo": "x", "simbolo": None, "tipo": "altro", "direzione": "neutra", "grave": False,
            "importanza": 1}
    return Card(**{**base, **kw})


# ---- 1. a grave news item whose company the check lost ----

def test_share_class_listing_is_a_candidate_of_the_bare_ticker():
    """3297 «JPMorgan Chase Downgrades Moog Inc. to Neutral»: the model said MOG, the catalog has MOG-A."""
    assert "MOG-A" in rules.candidates("MOG")
    assert "MOG-B" in rules.candidates("MOG")
    assert "BRK-B" in rules.candidates("BRK.B")
    title = "JPMorgan Chase Downgrades Moog Inc. to Neutral"
    assert rules.verify_symbol("MOG", ["JPM"], title, {"MOG-A": "Moog Inc.", "JPM": "JPMorgan Chase & Co."}) == "MOG-A"


def test_english_name_of_a_european_issuer_cites_it():
    """24846 «Munich Re Expects Net Profit to Fall Next Year» (model and tag MUV2.DE) lost its symbol: the catalog's
    name is «Münchener Rückversicherungs-Gesellschaft Aktiengesellschaft in München»."""
    muv = "Münchener Rückversicherungs-Gesellschaft Aktiengesellschaft in München"
    assert rules.verify_symbol("MUV2.DE", ["MUV2.DE"], "Munich Re Expects Net Profit to Fall Next Year",
                               {"MUV2.DE": muv}) == "MUV2.DE"


@pytest.mark.parametrize(("symbol", "name", "title"), [
    ("NESN.SW", "Nestlé S.A.", "Nestle cuts sales outlook"),  # accents
    ("RMS.PA", "Hermès International Société en commandite par actions", "Hermes sales slow in China"),
    ("TEF.MC", "Telefónica, S.A.", "Telefonica to cut 3,000 jobs"),
    ("PHIA.AS", "Koninklijke Philips N.V.", "Philips recalls sleep apnea devices"),  # a leading «Koninklijke»
    ("AD.AS", "Koninklijke Ahold Delhaize N.V.", "Ahold Delhaize beats estimates"),
    ("GLE.PA", "Société Générale Société anonyme", "Societe Generale shares slump"),
    ("ML.PA", "Compagnie Générale des Établissements Michelin Société en commandite par actions",
     "Michelin cuts guidance"),
    ("SGO.PA", "Compagnie de Saint-Gobain S.A.", "Saint-Gobain to buy US firm"),
    ("ITX.MC", "Industria de Diseño Textil, S.A.", "Inditex sales growth slows"),
    ("SAN.MC", "Banco Santander, S.A.", "Santander profit rises"),
    ("ERIC-B.ST", "Telefonaktiebolaget LM Ericsson (publ)", "Ericsson warns on profit"),
    ("LHA.DE", "Deutsche Lufthansa AG", "Lufthansa cuts outlook"),
    ("AI.PA", "L'Air Liquide S.A.", "Air Liquide raises margin target"),
    ("CFR.SW", "Compagnie Financière Richemont SA", "Richemont sales beat"),
    ("ABI.BR", "Anheuser-Busch InBev SA/NV", "AB InBev volumes fall"),
    ("ADP.PA", "Aeroports de Paris SA", "Jefferies Upgrades Groupe ADP to 'Buy'"),
])
def test_european_issuers_as_english_headlines_write_them(symbol, name, title):
    assert rules.verify_symbol(symbol, [symbol], title, {symbol: name}) == symbol


def test_a_generic_leading_word_does_not_cite_every_company_starting_with_it():
    """«Deutsche» alone is not Deutsche Bank (Deutsche Telekom, Deutsche Börse, Deutsche Lufthansa…)."""
    assert not rules.cited("Deutsche Telekom raises outlook", "DBK.DE", "Deutsche Bank Aktiengesellschaft")
    assert rules.cited("Deutsche Bank shares fall", "DBK.DE", "Deutsche Bank Aktiengesellschaft")


def test_rated_company_named_after_the_verb_when_the_models_ticker_is_wrong():
    """12705 «Wells Fargo Downgrades Carter's to Underweight»: the model said CART (Maplebear), the check dropped it
    and the alert was lost. The rated company is the one named after the rating verb."""
    title = "Wells Fargo Downgrades Carter's to Underweight"
    companies = {"CART": "Maplebear Inc.", "CRI": "Carter's, Inc.", "WFC": "Wells Fargo & Company"}
    assert rules.verify_symbol("CART", ["WFC"], title, companies) is None
    assert rules.resolve_subject(title, None, "CART", ["WFC"], companies) == "CRI"
    # thredUP (12704) is not in the catalog: nothing to resolve, never the bank
    title = "Wells Fargo Downgrades thredUP to Equalweight"
    assert rules.resolve_subject(title, None, "TRD", ["WFC"], {"WFC": "Wells Fargo & Company"}) is None


def test_lookup_words_take_the_headlines_head_and_the_rated_company():
    words = rules.lookup_words("Wells Fargo Downgrades Carter's to Underweight")
    assert "wells" in words and "carter's" in words
    assert "underweight" not in words
    assert "cheniere" in rules.lookup_words("Cheniere Inks Expanded Enel LNG Deal, Advances Sabine Pass Project")


# ---- 2. a wrong provider tag passing the check ----

def test_a_ticker_inside_another_issuers_name_is_not_a_citation():
    """6258 «Jefferies Upgrades Groupe ADP to 'Buy'» tagged ADP (Automatic Data Processing): «ADP» there is
    Aéroports de Paris."""
    title = "Jefferies Upgrades Groupe ADP to 'Buy'"
    assert not rules.cited(title, "ADP", "Automatic Data Processing, Inc.")
    assert rules.verify_symbol("ADP", ["ADP"], title, {"ADP": "Automatic Data Processing, Inc."}) is None
    companies = {"ADP": "Automatic Data Processing, Inc.", "ADP.PA": "Aeroports de Paris SA"}
    assert rules.resolve_subject(title, None, "ADP", ["ADP"], companies) == "ADP.PA"
    assert rules.cited("ADP Reports Strong Payroll Growth", "ADP", "Automatic Data Processing, Inc.")


def test_the_company_leading_the_headline_beats_a_tag_cited_later():
    """562 «Cheniere Inks Expanded Enel LNG Deal…» tagged ENEL.MI, 6812 «Vertex sinks…; Bayer strikes…» tagged
    BAYN.DE: the model kept the tag, the headline is about the company it starts with — when the headline names it
    by a brand, its whole name or its name's first two words. A first word alone is not enough (on 4000 stored
    readings it was more often an everyday word or a person: «Five Texas Law Enforcement Agencies…» → Five Below,
    «Live updates…» → Live Nation), so the real 562 keeps the model's reading; 6812 is ambiguous anyway (Vertex
    Pharmaceuticals and Vertex, Inc. are both listed)."""
    companies = {"ENEL.MI": "Enel SpA", "LNG": "Cheniere Energy, Inc."}
    title = "Cheniere Energy Inks Expanded Enel LNG Deal, Advances Sabine Pass Project"
    assert rules.resolve_subject(title, "ENEL.MI", "ENEL.MI", ["ENEL.MI"], companies) == "LNG"
    title = "Cheniere Inks Expanded Enel LNG Deal, Advances Sabine Pass Project"
    assert rules.resolve_subject(title, "ENEL.MI", "ENEL.MI", ["ENEL.MI"], companies) == "ENEL.MI"
    companies = {"BAYN.DE": "Bayer Aktiengesellschaft", "VRTX": "Vertex Pharmaceuticals Incorporated",
                 "VERX": "Vertex, Inc."}
    title = "Vertex Pharmaceuticals sinks on kidney drug delay; Bayer strikes $3.1B ADC deal"
    assert rules.resolve_subject(title, "BAYN.DE", "BAYN.DE", ["BAYN.DE"], companies) == "VRTX"
    title = "Vertex sinks on kidney drug delay; Bayer strikes $3.1B ADC deal"
    assert rules.resolve_subject(title, "BAYN.DE", "BAYN.DE", ["BAYN.DE"], companies) == "BAYN.DE"
    companies = {"FIVE": "Five Below, Inc.", "AXON": "Axon Enterprise, Inc."}
    title = "Five Texas Law Enforcement Agencies Deploy TASER 10"
    assert rules.resolve_subject(title, None, "AXON", ["AXON"], companies) is None


def test_analysts_holders_and_advisers_leading_the_headline_are_not_its_subject():
    """Seen on 4000 stored readings: «Bank of America Reaffirms Buy Rating on Amazon», «Wells Fargo Analyst Call
    Highlights…Deckers», «Berkshire Hathaway Reduces Stake in Nucor», «Oppenheimer Maintains Bullish Rating on
    Zscaler» (Bullish is listed too), «Citi Initiates Coverage of IREN Limited» (not Iren S.p.A.)."""
    companies = {"BAC": "Bank of America Corporation", "AMZN": "Amazon.com, Inc.", "WFC": "Wells Fargo & Company",
                 "DECK": "Deckers Outdoor Corporation", "BRK-A": "Berkshire Hathaway Inc.", "NUE": "Nucor Corporation",
                 "BLSH": "Bullish", "ZS": "Zscaler, Inc.", "IRE.MI": "Iren S.p.A.", "C": "Citigroup Inc."}
    for title, model, want in (
            ("Bank of America Reaffirms Buy Rating on Amazon", "AMZN", "AMZN"),
            ("Wells Fargo Analyst Call Highlights Competitive Headwinds for Deckers Brands in China", "DECK", "DECK"),
            ("Berkshire Hathaway Reduces Stake in Nucor Corporation", "NUE", "NUE"),
            ("Oppenheimer Maintains Bullish Rating on Zscaler", "ZS", "ZS")):
        assert rules.resolve_subject(title, model, model, [model], companies) == want, title
    assert rules.resolve_subject("Citi Initiates Coverage of IREN Limited with Buy Rating", None, "IREN.L", ["C"],
                                 companies) is None
    assert not rules.cited("Citi Initiates Coverage of IREN Limited", "IRE.MI", "Iren S.p.A.")
    assert rules.cited("Iren S.p.A. raises dividend", "IRE.MI", "Iren S.p.A.")


def test_a_brand_leading_the_headline_is_its_listed_company():
    """25368 «Maserati’s new turnaround bet: A Ferrari veteran…» tagged RACE.MI and STLAM.MI: Maserati is
    Stellantis, Ferrari is only cited."""
    companies = {"RACE.MI": "Ferrari N.V.", "STLAM.MI": "Stellantis N.V.", "STLAP.PA": "Stellantis N.V."}
    title = "Maserati’s new turnaround bet: A Ferrari veteran and Chinese technology"
    assert rules.resolve_subject(title, "RACE.MI", "RACE.MI", ["RACE.MI", "STLAM.MI"], companies) == "STLAM.MI"
    assert "STLAM.MI" in rules.brand_symbols(title)


def test_the_lead_does_not_override_a_relation_or_a_list():
    companies = {"AAPL": "Apple Inc.", "HNHPF": "Hon Hai Precision", "GOOGL": "Alphabet Inc."}
    assert rules.resolve_subject("Apple supplier Hon Hai profit falls", "HNHPF", "HNHPF", [], companies) == "HNHPF"
    assert rules.resolve_subject("Apple, Google face EU probe", "GOOGL", "GOOGL", [], companies) == "GOOGL"
    assert rules.resolve_subject("Apple and Alphabet shares fall", "GOOGL", "GOOGL", [], companies) == "GOOGL"


def test_resolution_keeps_a_right_reading():
    companies = {"TSLA": "Tesla, Inc.", "BNP.PA": "BNP Paribas SA", "CRM": "Salesforce, Inc.", "SAP.DE": "SAP SE",
                 "LLY": "Eli Lilly and Company"}
    t = "Tesla Falls 3% as BNP Paribas Downgrades on SpaceX Merger Collapse"
    assert rules.resolve_subject(t, "TSLA", "TSLA", ["BNP.PA"], companies) == "TSLA"
    t = "BNP Paribas Sends Brutal Warning on Some Stocks"
    assert rules.resolve_subject(t, None, "BNP.PA", ["BNP.PA"], companies) is None
    t = "Salesforce’s CFO Sees “Not Any Deceleration of Momentum.” Its Backlog Growth Just Slowed"
    assert rules.resolve_subject(t, "CRM", "CRM", ["SAP.DE"], companies) == "CRM"
    t = "Eli Lilly's Japanese Unit Warns of Supply Limits for Mounjaro Used for Weight Loss"
    assert rules.resolve_subject(t, "LLY", "LLY", ["LLY"], companies) == "LLY"
    # the model named no company: nothing is resolved
    assert rules.resolve_subject("Tesla and the market today", None, None, [], companies) is None


def test_two_listings_of_one_company_prefer_the_tag_then_milan():
    companies = {"RACE": "Ferrari N.V.", "RACE.MI": "Ferrari N.V.", "ENEL.MI": "Enel SpA"}
    t = "Ferrari raises guidance; Enel cited"
    assert rules.resolve_subject(t, "ENEL.MI", "ENEL.MI", ["RACE"], companies) == "RACE"
    assert rules.resolve_subject(t, "ENEL.MI", "ENEL.MI", [], companies) == "RACE.MI"


# ---- 3. the keyword rule's false alarms ----

def test_a_warning_without_a_financial_object_is_not_grave():
    """725: a supply limit is not a profit warning."""
    t = "Eli Lilly's Japanese Unit Warns of Supply Limits for Mounjaro Used for Weight Loss"
    assert not rules.rule_grave(t, card(direzione="negativa", tipo="prodotto_contratto"), "LLY")
    neg = card(direzione="negativa")
    for title in ("Acme Warns of Weak Demand, Shares Plunge", "Acme warns on profit",
                  "Ericsson warns of lower sales", "BNP Paribas Sends Brutal Warning on Tesla Stock",
                  "Acme issues revenue warning"):
        assert rules.rule_grave(title, neg, "ACME"), title


def test_an_authors_rating_tag_on_an_index_is_not_grave():
    """1201: «(Downgrade)» is a Seeking Alpha author's view on the S&P 500, not a rating action on a company."""
    t = "S&P 500: The Bounce Is Hitting Resistance, With More Volatility Expected (Downgrade)"
    assert not rules.rule_grave(t, card(direzione="negativa", tipo="mercato_generale"), None)
    assert rules.rule_grave("Morgan Stanley downgrades Nike", card(), None)
    assert rules.rule_grave("Tesla Stock Falls After Downgrade", card(direzione="negativa"), "TSLA")
    assert rules.rule_grave("Truist Securities Downgrades Motorola Solutions to Hold", card(), "MSI")


@pytest.mark.parametrize("title", [
    "Robinhood Addresses Cybersecurity and Encryption Standards",  # 7817
    "Principal Financial Group Reports System Disruption Following Suspicious Activity",  # 15931
])
def test_legal_tipo_needs_a_legal_or_regulatory_event(title):
    assert not rules.rule_grave(title, card(direzione="negativa", tipo="legale_regolatorio"), "HOOD")


def test_guidance_tipo_needs_a_guidance_event():
    """3817: a slower backlog growth (with the CFO's quote) is not a guidance cut."""
    t = ("Salesforce’s CFO Sees “Not Any Deceleration of Momentum.” Its Backlog Growth Just Slowed "
         "From 14% to 10%")
    assert not rules.rule_grave(t, card(direzione="negativa", tipo="stime_guidance"), "CRM")
    for title in ("Aon updates full-year outlook", "Munich Re Expects Net Profit to Fall Next Year",
                  "Acme sees 2027 revenue below estimates", "Acme lowers forecast"):
        assert rules.rule_grave(title, card(direzione="negativa", tipo="stime_guidance"), "ACME"), title


@pytest.mark.parametrize("title", [
    "Brave Sues Google Over Alleged Antitrust Violations",  # 14525: a private suit
    "BMW agrees to $23.7M settlement over X7 roof rails",  # 6854
    "TotalEnergies Threatens to Sue Germany Over Offshore Wind Reform",  # 16887
    "Levi & Korsinsky Commences Investigation into Salesforce Following Guidance Miss",  # 413: a law firm
    "Investor Rights Firm Investigates CrowdStrike's Acquisition of Zscaler",  # 11020
])
def test_a_private_suit_or_a_law_firms_investigation_is_not_grave_by_rule(title):
    """The gold set's rule: a legal news item is grave when an authority or a court acts, not on a private suit or a
    shareholder-rights firm's call for plaintiffs. The model's own grave flag still counts (`final_grave`)."""
    assert not rules.rule_grave(title, card(direzione="negativa", tipo="legale_regolatorio"), "ACME")


@pytest.mark.parametrize("title", [
    "SEC fines Acme $10 million", "SEC opens fraud probe into Acme",
    "EU antitrust regulators block Acme deal", "FDA rejects Acme's cancer drug", "Acme recalls 1 million cars",
    "Court rules against Acme in patent case", "Justice Department sues Acme over pricing",
    "NVIDIA Files Form NT 10-Q Disclosing Material Weaknesses in Financial Reporting",
    "Moody’s revises Stellantis outlook to negative on cash burn and margin risks",
    "Antitrust, multa da 100 milioni ad Acme",
])
def test_legal_events_stay_grave(title):
    assert rules.rule_grave(title, card(direzione="negativa", tipo="legale_regolatorio"), "ACME")


def test_the_lead_does_not_override_the_focus_an_everyday_word_or_a_grave_reading():
    """Seen measuring the fix on the gold set: 6870 «…Good News for Micron» (gold MU), 11020 «Investor Rights Firm
    Investigates CrowdStrike's…» («Investor» is Investor AB), 16523 «Nvidia leads chip stocks lower as Micron gets a
    downgrade» (a grave reading is never moved by the headline's shape)."""
    companies = {"DELL": "Dell Technologies Inc.", "MU": "Micron Technology, Inc.", "INVE-A.ST": "Investor AB (publ)",
                 "CRWD": "CrowdStrike Holdings, Inc.", "NVDA": "NVIDIA Corporation"}
    t = "Dell Sees “Nothing That Suggests” Server Memory Prices Will Fall. Good News for Micron"
    assert rules.resolve_subject(t, "MU", "MU", ["BNP.PA"], companies) == "MU"
    t = "Investor Rights Firm Investigates CrowdStrike's Acquisition of Zscaler"
    assert rules.resolve_subject(t, "CRWD", "CRWD", ["CRWD"], companies) == "CRWD"
    t = "Nvidia leads chip stocks lower as Micron gets a downgrade"
    assert rules.resolve_subject(t, "MU", "MU", ["SOXX"], companies, at_stake=True) == "MU"
    assert rules.resolve_subject(t, "MU", "MU", ["SOXX"], companies) == "NVDA"


def test_a_short_first_word_is_looked_up_with_the_next():
    """26416 «GE Vernova Inks Gas Turbine Deals…» (the model said XLI): GE Vernova, not GE Aerospace."""
    title = "GE Vernova Inks Gas Turbine Deals in Japan and Canada, Expands Global Power Footprint"
    assert "ge vernova" in rules.lookup_words(title)
    companies = {"GE": "GE Aerospace", "GEV": "GE Vernova Inc.", "XLI": "Industrial Select Sector SPDR Fund"}
    assert rules.resolve_subject(title, None, "XLI", ["XLI"], companies) == "GEV"


def test_a_criminal_referral_is_a_legal_event():
    t = "US Senator Elizabeth Warren Initiates Process for Criminal Referral of NVIDIA CEO Jensen Huang"
    assert rules.rule_grave(t, card(direzione="negativa", tipo="legale_regolatorio"), "NVDA")


def test_a_bare_ticker_finds_its_european_listing():
    """26601 «OHLA stock jumps 18% on sale of Czech unit…»: the model said OHLA, the catalog has OHLA.MC."""
    title = "OHLA stock jumps 18% on sale of Czech unit for €295 million to Vinci"
    assert rules.verify_symbol("OHLA", ["A2A.MI"], title, {"OHLA.MC": "Obrascón Huarte Lain, S.A."}) == "OHLA.MC"
    two = {"SAN.MC": "Banco Santander, S.A.", "SAN.PA": "Sanofi"}
    assert rules.verify_symbol("SAN", [], "SAN shares fall", two) is None  # two companies: not guessed


def test_a_ticker_written_with_another_exchange_is_not_the_us_listing():
    """19698 «AF Gruppen (OB:AFG) Stock Could Be 13% Undervalued…»: AFG on Oslo, not American Financial Group."""
    title = "AF Gruppen (OB:AFG) Stock Could Be 13% Undervalued On Current Cash Flow Views"
    assert not rules.cited(title, "AFG", "American Financial Group, Inc.")
    assert rules.cited(title, "AFG.OL", None)
    assert rules.cited("Did Flat Revenue Shift Moncler's (BIT:MONC) Narrative?", "MONC.MI", "Moncler S.p.A.")
    assert rules.cited("Nvidia (NasdaqGS:NVDA) rises", "NVDA", "NVIDIA Corporation")


@pytest.mark.parametrize("title", [
    "TransDigm Group Incorporated Trading Halt", "EU sues IBM over airport border delays",
    "AppLovin Shorted by Culper Research Over Alleged Scam Storefront Activity",
    "JPMorgan Chase Faces Regulatory Scrutiny Over AI Agent Liability Clauses",
])
def test_halts_authorities_and_short_sellers_stay_grave_by_the_legal_tipo(title):
    """Seen on 4000 stored readings: grave by the legal tipo before the change, and still."""
    assert rules.rule_grave(title, card(direzione="negativa", tipo="legale_regolatorio"), "ACME")


def test_partners_named_together_and_coins_do_not_lead():
    companies = {"GOOG": "Alphabet Inc.", "CRM": "Salesforce, Inc.", "XLM-USD": "Stellar", "ORCL": "Oracle Corporation"}
    t = "Google Cloud and Salesforce Announce 'Geminiforce' Strategic Partnership"
    assert rules.resolve_subject(t, "CRM", "CRM", ["CRM"], companies) == "CRM"
    t = "Stellar Cyber Joins Oracle Cloud Infrastructure (OCI) Security Solution Alliance"
    assert rules.resolve_subject(t, "ORCL", "ORCL", ["ORCL"], companies) == "ORCL"
