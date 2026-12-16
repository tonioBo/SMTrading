"""The podcast's script from the facts: numbers in Italian words, the five segments, the caption, the plain templates
when the local model wrote nothing."""

from datetime import date
from decimal import Decimal

from smtrading.podcast import copione as cp
from smtrading.podcast.edizioni import ITA, USA


def _fatti(**kw) -> cp.Fatti:
    base = {
        "edizione": USA, "giorno": date(2026, 12, 9),
        "indici": [cp.Indice("l'Esse e Pi cinquecento", "SPY", Decimal("0.42")), cp.Indice("il Nasdaq cento", "QQQ", Decimal("-1.6"))],
        "conti": [cp.Conto("Portafoglio Reale Alpaca", Decimal("12.40"), Decimal("0.31"))],
        "posizioni": [cp.Posizione("MSI", "Motorola Solutions", Decimal("0.035"), Decimal("-0.35"), Decimal("-1.8"),
                                Decimal(540), "USD", "Portafoglio Reale Alpaca")],
        "operazioni": [cp.Operazione("MSI", "Motorola Solutions", "buy", Decimal(1), Decimal("564.55"), "USD",
                                  "Portafoglio Reale Alpaca")],
        "segnali": [cp.Segnale("AAPL", "Apple", "Momentum", True), cp.Segnale("MCK", "McKesson", "Momentum", True),
                    cp.Segnale("BSX", "Boston Scientific", "Breakout", True)],
        "decisioni": [cp.Decisione("Approvata la strategia Momentum", "approvata")],
        "notizie": [cp.Notizia("Arete Research Downgrades Uber Technologies to Sell", "UBER", "Uber",
                            "giudizio_analisti", "negativa", True, True)],
    }
    base.update(kw)
    return cp.Fatti(**base)


def test_five_segments_in_order_and_title():
    c = cp.componi(_fatti())
    assert [s.tipo for s in c.segmenti] == ["apertura", "conti", "segnali", "notizie", "chiusura"]
    assert c.titolo == "SMTrading · Wall Street · 09/12"


def test_apertura_speaks_date_and_indices_in_words():
    a = cp.componi(_fatti()).segmenti[0].testo
    assert a.startswith("Benvenuti a SMTrading Wall Street")
    assert "mercoledì nove dicembre" in a
    assert "L'Esse e Pi cinquecento chiude in rialzo, più zero virgola quarantadue per cento" in a
    assert "il Nasdaq cento chiude in ribasso, meno uno virgola sei per cento" in a


def test_no_digits_in_the_spoken_numbers():
    c = cp.componi(_fatti())
    for s in c.segmenti:
        assert not any(ch.isdigit() for ch in s.testo), (s.tipo, s.testo)


def test_conti_segment():
    t = cp.componi(_fatti()).segmenti[1].testo
    assert ("Il Portafoglio Reale Alpaca chiude la giornata con un guadagno di dodici euro e quaranta, "
            "più zero virgola trentuno per cento.") in t
    assert "abbiamo comprato un'azione di Motorola Solutions a cinquecentosessantacinque dollari" in t
    assert ("Motorola Solutions, una frazione di azione: una perdita latente di trentacinque centesimi di euro, "
            "meno uno virgola otto per cento, con lo stop a cinquecentoquaranta dollari.") in t


def test_conti_empty_market():
    t = cp.componi(_fatti(conti=[], operazioni=[], posizioni=[], edizione=ITA)).segmenti[1].testo
    assert "non abbiamo conti reali" in t and "nessuna operazione" in t and "Nessuna posizione aperta" in t


def test_conto_without_pnl_and_loss():
    t = cp.componi(_fatti(conti=[cp.Conto("Reale Italia", None, None),
                                 cp.Conto("Reale Alpaca", Decimal("-3.5"), Decimal("-0.1"))])).segmenti[1].testo
    assert "Per il Reale Italia il risultato di oggi non è disponibile." in t
    assert "con una perdita di tre euro e cinquanta, meno zero virgola uno per cento" in t


def test_segnali_and_decisions():
    t = cp.componi(_fatti()).segmenti[2].testo
    assert ("Segnali d'ingresso scattati su Apple e McKesson, con la strategia Momentum; Boston Scientific, con la "
            "strategia Breakout.") in t
    assert cp.nome_strategia("Strategia momentum STR-406 su REA") == "la strategia momentum"
    assert cp.nome_strategia("Strategia STR-410 momentum su REA") == "la strategia momentum"
    assert cp.nome_strategia("STR-410") == "una delle nostre strategie"
    merged = cp.componi(_fatti(segnali=[cp.Segnale("MCK", "McKesson", "Strategia momentum STR-406 su REA", True),
                                        cp.Segnale("BSX", "Boston Scientific", "Strategia STR-410 momentum su REA",
                                                   True)])).segmenti[2].testo
    assert "Segnali d'ingresso scattati su McKesson e Boston Scientific, con la strategia momentum." in merged
    assert "vicin" not in t.lower()
    assert "una decisione; quella che conta: Approvata la strategia Momentum, approvata." in t
    t = cp.componi(_fatti(segnali=[], decisioni=[])).segmenti[2].testo
    assert "Nessun segnale d'ingresso scattato oggi" in t and "Nessuna decisione" in t
    t = cp.componi(_fatti(segnali=[], mancanti=["segnali"])).segmenti[2].testo
    assert "I segnali d'ingresso stasera non sono disponibili." in t and "Nessun segnale" not in t


def test_news_one_sentence_per_item_model_or_template():
    two = [cp.Notizia("Arete Research Downgrades Uber Technologies to Sell", "UBER", "Uber", "giudizio_analisti",
                      "negativa", True, True),
           cp.Notizia("Meta loses EU case", "META", "Meta", "legale_regolatorio", "negativa", False, False)]
    f = _fatti(notizie=two)
    t = cp.componi(f, {"notizie": ["Giornata difficile per Uber, bocciata da un analista.", None]}).segmenti[3].testo
    assert t == ("E ora le notizie della giornata. Giornata difficile per Uber, bocciata da un analista. "
                 "Una notizia negativa su Meta, riguardo il fronte legale e regolatorio.")
    extra = cp.componi(f, {"notizie": ["Uno.", "Due.", "Una notizia inventata sulla Fed."]}).segmenti[3].testo
    assert "Fed" not in extra
    plain = cp.componi(f).segmenti[3].testo
    assert ("Attenzione: una notizia negativa su Uber, riguardo i giudizi degli analisti: "
            "un titolo che seguiamo da vicino.") in plain
    assert "nessuna notizia di rilievo" in cp.componi(_fatti(notizie=[])).segmenti[3].testo


def test_in_breve_is_factual():
    a = cp.componi(_fatti()).segmenti[0].testo
    assert "In breve: oggi un'operazione eseguita, una posizione aperta su questo mercato e una notizia da raccontare." in a


def test_chiusura_disclaimer_and_next_edition():
    usa = cp.componi(_fatti()).segmenti[4].testo
    assert "informazione, non un consiglio d'investimento" in usa and "domani" in usa
    assert "Appuntamento a domani: alle diciotto con l'Europa e alle ventidue e trenta con Wall Street." in usa
    assert "Borsa Italiana" not in usa
    ita = cp.componi(_fatti(edizione=ITA)).segmenti[4].testo
    assert "È tutto per questa edizione di SMTrading Europa." in ita
    assert "Appuntamento a stasera alle ventidue e trenta con Wall Street." in ita


def test_europe_edition_copy():
    eu = _fatti(edizione=ITA, indici=[cp.Indice("il Futsi Mib", "ETFMIB.MI", Decimal("0.5")),
                                      cp.Indice("il Dax", "EXS1.DE", Decimal("-0.25")),
                                      cp.Indice("l'Euro Stocks cinquanta", "EXW1.DE", Decimal("0.1"))])
    c = cp.componi(eu)
    a = c.segmenti[0].testo
    assert a.startswith("Benvenuti a SMTrading Europa, il podcast di fine giornata")
    assert "la seduta delle borse europee si è appena chiusa" in a
    assert ("Il Futsi Mib chiude in rialzo, più zero virgola cinque per cento, il Dax chiude in ribasso, meno zero "
            "virgola venticinque per cento e l'Euro Stocks cinquanta chiude in rialzo") in a
    assert "una posizione aperta sui mercati europei" in a
    assert c.titolo == "SMTrading · Europa · 09/12"
    assert c.sommario.startswith("🇪🇺 SMTrading · Europa · 09/12")
    assert "ETFMIB.MI +0,50% · EXS1.DE -0,25% · EXW1.DE +0,10%" in c.sommario
    text = " ".join(s.testo for s in c.segmenti) + c.sommario
    assert "Borsa Italiana" not in text and "Piazza Affari" not in text


def test_caption_written_with_digits_and_short():
    s = cp.componi(_fatti()).sommario
    assert s.startswith("🇺🇸 SMTrading · Wall Street · 09/12")
    assert "SPY +0,42% · QQQ -1,60%" in s
    assert "Portafoglio Reale Alpaca: +12,40 € (+0,31%)" in s
    assert "⚠️ Arete Research" in s and "non consiglio d'investimento" in s
    long = _fatti(notizie=[cp.Notizia("x" * 300, None, None, None, None, False, False)] * 20)
    assert len(cp.componi(long).sommario) <= cp.CAPTION_MAX


def test_routine_decisions_are_only_counted_and_codes_dropped():
    notes = [cp.Decisione("Ciclo mattino 09/12 (SAN-1185)", "informativa"), cp.Decisione("Sentinella", None)]
    t = cp.componi(_fatti(decisioni=notes)).segmenti[2].testo
    assert "registrato due note, tutte informative: nessuna strategia approvata o respinta." in t
    assert "SAN" not in t
    t = cp.componi(_fatti(decisioni=[*notes, cp.Decisione("Nuova strategia STR-007 (SAN-1)", "respinta")])).segmenti[2].testo
    assert "tre decisioni; quella che conta: Nuova strategia, respinta." in t


def test_template_line_uses_the_italian_riassunto_without_digits():
    n = cp.Notizia("Arete Research Downgrades Uber Technologies to Sell", "UBER", "Uber", "giudizio_analisti",
                   "negativa", True, True, riassunto="Arete Research boccia Uber con un giudizio di vendita.")
    assert cp.riga_notizia(n) == ("Attenzione: Arete Research boccia Uber con un giudizio di vendita "
                                  "(un titolo che seguiamo da vicino).")
    calm = cp.Notizia("Meta loses EU case", "META", "Meta", "legale_regolatorio", "negativa", False, False,
                      riassunto="Meta perde la causa europea sulla pubblicità")
    assert cp.riga_notizia(calm) == "Meta perde la causa europea sulla pubblicità."
    digits = cp.Notizia("Meta fined $1.2 billion", "META", "Meta", "legale_regolatorio", "negativa", False, False,
                        riassunto="Meta multata per 1,2 miliardi.")
    assert cp.riga_notizia(digits) == "Una notizia negativa su Meta, riguardo il fronte legale e regolatorio."


def test_codes_spoken_in_full_in_the_script_not_in_the_caption():
    f = _fatti(decisioni=[cp.Decisione("Ingresso PANW su REA", "approvata")])
    f.nomi = {"PANW": "Palo Alto Networks"}
    c = cp.componi(f)
    assert "Ingresso Palo Alto Networks sul conto reale USA, approvata" in c.segmenti[2].testo
    assert all("PANW" not in s.testo and "REA" not in s.testo.split() for s in c.segmenti)
