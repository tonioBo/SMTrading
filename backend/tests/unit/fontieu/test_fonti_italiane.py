"""Italian sources (18/12/2026): the registry's two entries, dates in Italian time, the filter that keeps only the
followed titles and the market's news, the wait after a failure, the guards on an untrusted feed, and which titles an
Italian text names (`nomi_it`, real headlines of 18/12 and hard cases)."""

import dataclasses
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from smtrading.fontieu import attese, feed, filtro, fonti, nomi_it, prompt, simboli

FIX = Path(__file__).parents[2] / "fixtures" / "fontieu"
TELEBORSA = (FIX / "rss_teleborsa.xml").read_bytes()
ISTAT = (FIX / "rss_istat.xml").read_bytes()
NOW = datetime(2026, 12, 18, 21, 0, tzinfo=UTC)

SEGUITI = {
    "A2A.MI": "A2A S.p.A.", "ABI.BR": "Anheuser-Busch InBev SA/NV", "AD.AS": "Koninklijke Ahold Delhaize N.V.",
    "AZM.MI": "Azimut Holding S.p.A.", "BAMI.MI": "Banco BPM S.p.A.", "BMPS.MI": "Banca Monte dei Paschi di Siena S.p.A.",
    "CPR.MI": "Davide Campari-Milano N.V.", "DG.PA": "Vinci SA", "DIA.MI": "DiaSorin S.p.A.", "ENEL.MI": "Enel SpA",
    "ENI.MI": "Eni S.p.A.", "EOAN.DE": "E.ON SE", "G.MI": "Assicurazioni Generali S.p.A.", "HER.MI": "Hera S.p.A.",
    "INGA.AS": "ING Groep N.V.", "INW.MI": "Infrastrutture Wireless Italiane S.p.A.", "IP.MI": "Interpump Group S.p.A.",
    "IRE.MI": "Iren SpA", "ISP.MI": "Intesa Sanpaolo", "LDO.MI": "Leonardo S.p.a.",
    "MB.MI": "Mediobanca Banca di Credito Finanziario S.p.A.", "PIRC.MI": "Pirelli & C. S.p.A.", "PRY.MI": "Prysmian S.p.A.",
    "PST.MI": "Poste Italiane S.p.A.", "RACE.MI": "Ferrari N.V.", "SAP.DE": "SAP SE", "SIE.DE": "Siemens Aktiengesellschaft",
    "STLAM.MI": "Stellantis N.V.", "STMMI.MI": "STMicroelectronics N.V.", "TIT.MI": "Telecom Italia S.p.A.",
    "TRN.MI": "Terna S.p.A.", "UCG.MI": "UniCredit S.p.A.", "UNI.MI": "Unipol Assicurazioni S.p.A.",
    "BAYN.DE": "Bayer Aktiengesellschaft", "FCT.MI": "Fincantieri S.p.A.", "REY.MI": "Reply S.p.A.", "EUNL.DE": "iShares Core MSCI World UCITS ETF USD (Acc)",
}


# --- the registry ------------------------------------------------------------------------------------------------


def test_italian_sources_with_their_terms_and_no_excluded_site():
    by = {f.codice: f for f in fonti.FONTI_BASE}
    t, i = by["teleborsa"], by["istat"]
    assert (t.lingua, t.paese, t.esito_termini, t.filtro, t.fuso) == ("it", "IT", "dubbia", "titoli_o_mercato", "Europe/Rome")
    assert t.ogni_min == 30  # the feed's own <ttl>
    assert "non commerciali" in t.termini and "sistemi automatizzati" in t.termini  # both clauses, for the owner
    assert t.termini.startswith("NON ACCENDERE senza il consenso scritto di Teleborsa o una decisione di Matteo: i termini "
                                "generali del sito vietano i sistemi automatizzati")
    assert (i.lingua, i.esito_termini, i.filtro) == ("it", "consentita", "macro_it") and "CC BY 4.0" in i.termini
    for f in fonti.FONTI_BASE:
        assert not any(x in f.url for x in ("ansa.it", "ilsole24ore", "borsaitaliana", "emarketstorage", "1info"))


def test_the_reader_names_neither_the_project_nor_the_owner():
    assert feed.USER_AGENT == "lettore-feed/1.0"


# --- reading -----------------------------------------------------------------------------------------------------


def test_real_samples_accents_entities_and_time():
    v = feed.parse_feed(TELEBORSA, "Europe/Rome")
    assert len(v) == 5
    stm = next(x for x in v if x.titolo.startswith("Stm"))
    assert stm.titolo == 'Stm, Urso: "Risultato straordinario" il 93% di sì dei lavoratori all\'intesa'
    assert "dei sì i lavoratori di Stm hanno approvato" in stm.sommario and "&#" not in stm.sommario[:150]
    assert stm.pubblicata == datetime(2026, 12, 18, 12, 32, 43, tzinfo=UTC)
    i = feed.parse_feed(ISTAT, "Europe/Rome")
    assert i[0].titolo == "Produzione nelle costruzioni – Ottobre 2026"
    assert i[0].pubblicata == datetime(2026, 12, 18, 10, 0, 56, tzinfo=UTC)


def _one(date: str, encoding: str = "utf-8", titolo: str = "Società: utile in crescita, perché è così") -> bytes:
    return (f'<?xml version="1.0" encoding="{encoding}"?><rss version="2.0"><channel><item><title>{titolo}</title>'
            f"<link>https://x.example/1</link><pubDate>{date}</pubDate></item></channel></rss>").encode(encoding)


@pytest.mark.parametrize(("date", "utc"), [
    ("Fri, 18 Dec 2026 09:00:00", datetime(2026, 12, 18, 8, 0, tzinfo=UTC)),  # no zone: Italian winter time
    ("Wed, 15 Jul 2026 09:00:00", datetime(2026, 7, 15, 7, 0, tzinfo=UTC)),  # and summer time
    ("Wed, 15 Jul 2026 09:00:00 CEST", datetime(2026, 7, 15, 7, 0, tzinfo=UTC)),  # a zone name not understood
    ("Fri, 18 Dec 2026 09:00:00 +0100", datetime(2026, 12, 18, 8, 0, tzinfo=UTC)),
    ("Fri, 18 Dec 2026 09:00:00 GMT", datetime(2026, 12, 18, 9, 0, tzinfo=UTC)),
])
def test_a_date_without_zone_is_italian_time(date, utc):
    assert feed.parse_feed(_one(date), "Europe/Rome")[0].pubblicata == utc


def test_a_date_without_zone_stays_utc_for_the_other_sources():
    assert feed.parse_feed(_one("Fri, 18 Dec 2026 09:00:00"))[0].pubblicata == datetime(2026, 12, 18, 9, 0, tzinfo=UTC)


@pytest.mark.parametrize("enc", ["iso-8859-1", "windows-1252", "utf-16"])
def test_other_encodings_keep_the_accents(enc):
    assert feed.parse_feed(_one("Fri, 18 Dec 2026 09:00:00 GMT", enc))[0].titolo == "Società: utile in crescita, perché è così"


def test_a_changed_format_is_an_error_not_an_empty_reading():
    with pytest.raises(feed.FeedError, match="formato"):
        feed.parse_feed(_one("18/12/26"))
    assert feed.parse_feed(b'<rss version="2.0"><channel><title>x</title></channel></rss>') == []  # really empty


@pytest.mark.parametrize("link", ["javascript:alert(1)", "file:///etc/passwd", "ftp://x.example/a", "http://[rotto/1"])
def test_an_item_with_a_bad_link_is_left_out_and_the_others_stay(link):
    good = _one("Fri, 18 Dec 2026 09:00:00 GMT").decode()
    bad = f"<item><title>B</title><link>{link}</link><pubDate>Fri, 18 Dec 2026 09:00:00 GMT</pubDate></item>"
    body = good.replace("</channel>", bad + "</channel>").encode()
    assert [v.link for v in feed.parse_feed(body)] == ["https://x.example/1"]


async def test_a_redirect_is_followed_only_to_a_public_https_site():
    seen = []

    def h(req: httpx.Request) -> httpx.Response:
        seen.append(str(req.url))
        to = {"/ok": "https://b.example/rss", "/http": "http://b.example/rss", "/lan": "https://192.168.1.5/rss",
              "/giro": "/giro"}.get(req.url.path)
        return httpx.Response(302, headers={"location": to}) if to else httpx.Response(200, content=b"<rss/>")

    async with httpx.AsyncClient(transport=httpx.MockTransport(h)) as http:
        assert await feed.scarica(http, "https://a.example/ok") == b"<rss/>"
        for path in ("/http", "/lan", "/giro"):
            with pytest.raises(feed.FeedError):
                await feed.scarica(http, f"https://a.example{path}")
    assert not any(u.startswith("http://") or "192.168" in u for u in seen)


@pytest.mark.parametrize("host", ["127.0.0.1.", "127.1", "0x7f.0.0.1", "2130706433", "host.docker.internal.", "nas.fritz.box",
                                  "router.home.arpa", "localhost", "[64:ff9b::192.168.1.5]", "[::ffff:10.0.0.1]",
                                  "169.254.169.254", "10.0.0.1", "nas.lan."])
def test_addresses_that_are_not_public(host):
    assert not fonti._public_https(f"https://{host}/rss")


@pytest.mark.parametrize("host", ["www.istat.it", "www.istat.it.", "8.8.8.8", "a1.example", "1info.it", "xn--caff-8oa.it"])
def test_public_addresses(host):
    assert fonti._public_https(f"https://{host}/rss")


async def test_errors_tell_whose_fault_they_are():
    def h(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/giu":
            raise httpx.ConnectError("x")
        return httpx.Response(int(req.url.path[1:]))

    async with httpx.AsyncClient(transport=httpx.MockTransport(h)) as http:
        for path, guasto in (("giu", "connessione"), ("503", "server"), ("404", None), ("403", None), ("429", None)):
            with pytest.raises(feed.FeedError) as e:
                await feed.scarica(http, f"https://a.example/{path}")
            assert e.value.guasto == guasto, path


def test_date_with_minus_zero_is_utc_and_dc_date_is_read():
    (v,) = feed.parse_feed(_one("Fri, 18 Dec 2026 09:00:00 -0000"), "Europe/Rome")
    assert v.pubblicata == datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
    body = (b'<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/"><channel><item><title>T</title>'
            b"<link>https://x.example/1</link><dc:date>2026-12-18T09:00:00+01:00</dc:date></item></channel></rss>")
    (v,) = feed.parse_feed(body)
    assert v.pubblicata == datetime(2026, 12, 18, 8, 0, tzinfo=UTC)


async def test_a_feed_too_large_is_refused(monkeypatch):
    monkeypatch.setattr(feed, "MAX_FEED_BYTES", 100)
    transport = httpx.MockTransport(lambda r: httpx.Response(200, content=b"x" * 101))
    async with httpx.AsyncClient(transport=transport) as http:
        with pytest.raises(feed.FeedError, match="grande"):
            await feed.scarica(http, "https://a.example/rss")


# --- the filter --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("titolo", "entra"), [
    ("Piazza Affari: in rialzo immobiliare, assicurazioni e tlc. Giù le utility", True),
    ("Positiva la giornata per la Borsa di Milano, allineata ai mercati europei", True),
    ("Wunsch (BCE), possibili nuovi inasprimenti ma non troppo restrittivi", True),
    ("Banca d'Italia conferma Pil per quest'anno e il 2027 al 0,9% e 0,7%", True),
    ("Istat, a ottobre fatturato dell'industria +0,5% sul mese", True),
    ("Borsa, sospese dalle negoziazioni BFF Bank e Abitare In", True),
    ("Spread BTP-Bund in lieve rialzo", True),
    ("M5 presenta il treno di Natale", False),
    ("Procedure estetiche a 1,48 milioni in Italia, al Senato la richiesta un albo dei medici estetici", False),
    ("Ricchezza fa rima con Cap: nei quartieri \"top\" 2,2% popolazione ma 18% reddito", False),
    ("Giocamondo Study, ricavi sfiorano i 27 milioni nell'esercizio 2025-26", False),
    ("Giappone, inflazione accelera al +2,3% su anno a novembre", False),
    ("Nike verso una seduta in rosso dopo i conti sotto le attese", False),
])
def test_market_news_without_a_followed_title(titolo, entra):
    assert filtro.tiene("titoli_o_mercato", titolo, []) is entra


def test_a_followed_title_always_enters_but_the_day_calendar_never():
    assert filtro.tiene("titoli_o_mercato", "Enav, 2026 da record", ["ENAV.MI"])
    assert not filtro.tiene("titoli_o_mercato", "Eventi e scadenze del 18 dicembre 2026", ["ENI.MI"])
    assert not filtro.tiene("titoli_o_mercato", "Appuntamenti macroeconomici del 18 dicembre 2026", [])
    assert filtro.tiene(None, "Christine Lagarde: interview", [])  # the sources without a filter: as before


def test_istat_only_the_economic_indicators():
    kept = [v.titolo for v in feed.parse_feed(ISTAT) if filtro.tiene("macro_it", v.titolo, [])]
    assert kept == ["Produzione nelle costruzioni – Ottobre 2026", "Fatturato dell’industria e dei servizi – Ottobre 2026"]
    for t in ("Prezzi al consumo (dati provvisori) – Dicembre 2026", "Occupati e disoccupati – Novembre 2026",
              "Produzione industriale – Ottobre 2026", "Stima preliminare del Pil – IV trimestre 2026",
              "Fiducia dei consumatori e delle imprese – Dicembre 2026", "Commercio con l’estero e prezzi all’import"):
        assert filtro.tiene("macro_it", t, []), t
    for t in ("Bilancio demografico mensile – settembre 2026", "Concorso pubblico a 46 posti di tecnologo",
              "Estrazioni di risorse minerali non energetiche"):
        assert not filtro.tiene("macro_it", t, []), t


# --- the wait between two readings -------------------------------------------------------------------------------


def test_backoff_doubles_up_to_six_hours_and_a_success_clears_it():
    f = next(x for x in fonti.FONTI_BASE if x.codice == "bce_comunicati")
    bad = {"voci": 0, "nuove": 0, "errore": "HTTP 404"}
    stato, waits = None, []
    for _ in range(7):
        stato = attese.prossima(f, bad, stato, NOW)
        waits.append(round((datetime.fromisoformat(stato["dopo"]) - NOW).total_seconds() / 60))
    assert waits == [15, 30, 60, 120, 240, 360, 360] and stato["falliti"] == 7
    assert attese.in_attesa(stato, f, NOW + timedelta(minutes=300))
    assert not attese.in_attesa(stato, f, NOW + timedelta(minutes=360))
    assert attese.prossima(f, {"voci": 3, "nuove": 0, "errore": None}, stato, NOW) is None
    tele = next(x for x in fonti.FONTI_BASE if x.codice == "teleborsa")
    ok = attese.prossima(tele, {"voci": 3, "nuove": 0, "errore": None}, stato, NOW)
    assert ok["falliti"] == 0 and ok["dopo"] == (NOW + timedelta(minutes=30)).isoformat()
    assert not attese.in_attesa(None, f, NOW) and not attese.in_attesa({"dopo": "boh", "url": f.url}, f, NOW)


def _minuti(stato):
    return None if stato is None else round((datetime.fromisoformat(stato["dopo"]) - NOW).total_seconds() / 60)


@pytest.mark.parametrize("guasto", ["connessione", "server"])
def test_the_network_and_a_server_down_wait_at_most_an_hour(guasto):
    f = next(x for x in fonti.FONTI_BASE if x.codice == "bce_comunicati")
    bad = {"voci": 0, "nuove": 0, "errore": "x", "guasto": guasto}
    stato, waits = None, []
    for _ in range(6):
        stato = attese.prossima(f, bad, stato, NOW)
        waits.append(_minuti(stato))
    assert waits == [15, 30, 60, 60, 60, 60]
    # then a broken feed starts its own count: the hours without network are not the source's
    assert _minuti(attese.prossima(f, {"voci": 0, "nuove": 0, "errore": "HTTP 404"}, stato, NOW)) == 15


def test_our_own_failure_is_no_wait():
    f = next(x for x in fonti.FONTI_BASE if x.codice == "bce_comunicati")
    assert attese.prossima(f, {"voci": 3, "nuove": 0, "errore": "scrittura non riuscita", "guasto": "nostro"}, None, NOW) is None


def test_the_wait_belongs_to_the_address_and_to_the_switch_and_a_clock_ahead_does_not_count():
    f = next(x for x in fonti.FONTI_BASE if x.codice == "bce_comunicati")
    stato = attese.prossima(f, {"voci": 0, "nuove": 0, "errore": "HTTP 404"}, None, NOW, accensione=2)
    subito = NOW + timedelta(minutes=1)
    assert attese.in_attesa(stato, f, subito, accensione=2)
    assert not attese.in_attesa(stato, dataclasses.replace(f, url="https://www.ecb.europa.eu/altro"), subito, accensione=2)
    assert not attese.in_attesa(stato, f, subito, accensione=3)
    assert not attese.in_attesa(stato, f, NOW - timedelta(days=30), accensione=2)  # stored with the clock a month ahead


def test_all_sources_down_together_is_our_network():
    giu, su = {"errore": "x", "guasto": "connessione"}, {"errore": None}
    assert attese.rete_nostra([("a.example", giu), ("b.example", giu)])
    assert not attese.rete_nostra([("a.example", giu), ("a.example", giu)])  # two feeds of one site
    assert not attese.rete_nostra([("a.example", giu), ("b.example", su)])
    assert not attese.rete_nostra([("a.example", giu), ("b.example", {"errore": "x", "guasto": "server"})])
    assert not attese.rete_nostra([])


# --- which titles an Italian text names --------------------------------------------------------------------------

REALI = [  # headlines of 18/12/2026, labelled by hand
    ("OPAS MPS, le adesioni salgono al 2,89%", ["BMPS.MI"]),
    ("Intesa Sanpaolo, Cda conferma dichiarazioni su aumento di capitale per OPAS su MPS", ["BMPS.MI", "ISP.MI"]),
    ("Seco, Mediobanca alza TP e conferma \"outperform\": fiducia nella guidance 2027", []),
    ("Stm, Urso: \"Risultato straordinario\" il 93% di sì dei lavoratori all'intesa", ["STMMI.MI"]),
    ("Fincantieri-Leonardo, Osn firma con Navarm il contratto per le navi Ags della Marina", ["FCT.MI", "LDO.MI"]),
    ("Tim e BEI: finanziamento da 500 milioni euro per sviluppo 5G, cloud e data center in Italia", ["TIT.MI"]),
    ("Senza direzione Milano e gli altri mercati europei, male Stellantis", ["STLAM.MI"]),
    ("Utility in calo a Piazza Affari. A2A cede il 5,07%, Iren il 2,44%, Enel il 2,08%, Hera l'1,34%",
     ["A2A.MI", "ENEL.MI", "HER.MI", "IRE.MI"]),
    ("Acea Energia diventa Plenitude dal 2027", ["ENI.MI"]),
    ("Antitrust: avviata istruttoria nei confronti di Enel Energia", ["ENEL.MI"]),
    ("UniCredit rimborsa anticipatamente i Tier 2 da 586,3 milioni", ["UCG.MI"]),
    ("Banca Macerata, Cda delibera rafforzamento patrimoniale", []),
    ("Montopoli in Val d'Arno: fibra ultraveloce per oltre 6mila immobili", []),
]
DIFFICILI = [  # written for the test: ambiguous words, tickers that are Italian words, accents, other companies
    ("Stati Generali della finanza, l'intervento del ministro", []),
    ("Elezioni generali in Spagna, spese generali in aumento", []),
    ("Generali, utile in crescita nei nove mesi", ["G.MI"]),
    ("Banca Generali, raccolta netta a 600 milioni", []),
    ("Intesa tra governo e sindacati sul contratto", []),
    ("Protocollo d'Intesa tra ABI e Consob sulle banche", []),
    ("Opas, Intesa: avanti su Mps", ["BMPS.MI", "ISP.MI"]),
    ("La terna arbitrale della finale", []),
    ("Terna arbitrale scelta per la finale", []),
    ("Terna, investimenti per 23 miliardi nel piano", ["TRN.MI"]),
    ("Leonardo da Vinci in mostra a Milano", []),
    ("Leonardo Di Caprio investe in una startup", []),
    ("Commessa dell'elicottero a Leonardo S.p.A.", ["LDO.MI"]),
    ("Mario Ferrari nominato direttore finanziario", []),
    ("F1, Ferrari in pole con Leclerc", []),
    ("Ferrari, ricavi oltre le attese", ["RACE.MI"]),
    ("L'AD e il DG lasciano: cambio al vertice", []),  # AD.AS, DG.PA
    ("ABI, mutui in crescita; IP e UNI firmano un accordo con la DIA", []),
    ("E on line il bando; ing. Rossi presidente", []),
    ("Poste le basi per la fusione", []),
    ("Poste Italiane entra nel capitale", ["PST.MI"]),
    ("Accordo dell'Eni in Libia", ["ENI.MI"]),
    ("Geni e convenienti: i nuovi farmaci", []),
    ("Tim Cook a Milano", []),
    ("Azimut Yachts vara un nuovo modello", []),
    ("Siemens Energy taglia la guidance", []),
    ("Secondo Mediobanca il settore moda crescerà", []),
    ("Mediobanca, Equita alza il target price", ["MB.MI"]),
    ("Enel (BIT: ENEL) quota 8 euro; su EUNL.DE flussi in entrata", ["ENEL.MI", "EUNL.DE"]),
    ("Vinci alla lotteria con un euro", []),
    ("Sindacato autonomo di polizia Sap: servono più agenti", []),
    ("UNICREDIT E ENI IN RIALZO", ["ENI.MI", "UCG.MI"]),
    ("Reply via mail entro lunedì", []),
    # found on a fresh sample (Italian Wikinews, 19/12): sponsors and players in match reports, streets, places
    ("Basket, Serie A maschile: 1ª giornata. Enel Brindisi 88 – 80 referto", []),
    ("Calcio, Serie B: 22ª giornata. Arbitro: Angelo Cervellera. Koné 13' Ferrari 39'", []),
    ("Incendio in Via Davide Campari, chiusa Piazza Pirelli", []),
    ("Giordano Campari campione di pugilato", []),
    ("Protesta davanti al grattacielo Pirelli; treni fermi a Milano Greco Pirelli", []),
    ("I resti del tempio dedicato ad Hera", []),
    ("Piazza Affari, Enel guadagna il 2%", ["ENEL.MI"]),
    ("«MPs call for minimum drink prices», la Fondazione Mps al Palio", []),
    ("Garzelli (Acqua & Sap.) vince; i consiglieri nazionali SAP: basta aggressioni agli agenti", []),
    ("Tra i fornitori Edison, E.on e Hera", ["EOAN.DE", "HER.MI"]),
    # independent review of 19/12
    ("Ferrari, Leclerc: possiamo lottare per il titolo", []),
    ("Ferrari, Hamilton: 'Il titolo è lontano'", []),
    ("Ferrari, Vasseur: la situazione migliora", []),
    ("Ferrari, il titolo cede il 3% in Borsa dopo l'addio di Hamilton", ["RACE.MI"]),
    ("F1 fa bene ai conti: Ferrari, azioni in rialzo", ["RACE.MI"]),
    ("Ferrari: titolo in rosso a Piazza Affari", ["RACE.MI"]),
    ("Crac Ferrari Immobiliare, arrestato l'amministratore", []),
    ("Leonardo, 5 anni, scomparso a Napoli", []),
    ("Leonardo, 5 anni di manutenzione per gli elicotteri della Marina", ["LDO.MI"]),
    ("Leonardo, contratto da 500 milioni in Polonia", ["LDO.MI"]),
    ("Generali in congedo contro il ministro", []),
    ("Generali in rialzo dopo i conti", ["G.MI"]),
    ("Vinci un viaggio a Parigi con Enel", ["ENEL.MI"]),
    ("Vinci, concessioni in crescita in Francia", ["DG.PA"]),
    ("Bayer Monaco, crollo in Champions", []),
    ("Bayer, crollo in Borsa dopo la sentenza", ["BAYN.DE"]),
    ("Iren Limited crolla al Nasdaq dopo i conti", []),
    ("Iren SpA, via libera al bond", ["IRE.MI"]),
    ("Mediobanca Research: Eni da comprare", ["ENI.MI"]),
    ("Intesa, Barclays taglia rating", ["ISP.MI"]),
    ("BMPS debole in Borsa", ["BMPS.MI"]),
    ("DiaSorin, referto in 15 minuti per il nuovo test", ["DIA.MI"]),
]


@pytest.mark.parametrize(("titolo", "attesi"), REALI + DIFFICILI)
def test_titles_named_by_an_italian_text(titolo, attesi):
    assert simboli.collega(titolo, SEGUITI, "it") == attesi


def test_another_company_with_the_name_of_a_followed_one():
    assert simboli.collega("Avio Aero (GE) investe a Brindisi", {"AVIO.MI": "Avio S.p.A."}, "it") == []
    assert simboli.collega("Avio, contratto per Vega", {"AVIO.MI": "Avio S.p.A."}, "it") == ["AVIO.MI"]


PAROLE = {"SU.PA": "Schneider Electric S.E.", "DIA.MI": "DiaSorin S.p.A.", "TEN.MI": "Tenaris S.A.",
          "IP.MI": "Interpump Group S.p.A.", "UNI.MI": "Unipol Assicurazioni S.p.A.", "SAN.MC": "Banco Santander, S.A.",
          "SAN.PA": "Sanofi", "EL.PA": "EssilorLuxottica Société anonyme", "AIR.PA": "Airbus SE",
          "BBVA.MC": "Banco Bilbao Vizcaya Argentaria, S.A.", "IBE.MC": "Iberdrola, S.A.", "RWE.DE": "RWE Aktiengesellschaft",
          "ALFA.ST": "Alfa Laval AB", "SIE.DE": "Siemens Aktiengesellschaft"}


@pytest.mark.parametrize(("testo", "lingua", "attesi"), [
    ("ACCIONA, S.A.: LA SOCIEDAD COMUNICA SU INTENCION DE EMITIR BONOS", "es", []),
    ("DIA Y HORA DE LA JUNTA EN SAN SEBASTIAN: EL ORDEN", "es", []),
    ("AIR FRANCE: RESULTATS", "fr", []),
    ("SIE UND DIE BANK", "de", []),
    ("SCHNEIDER ELECTRIC COMUNICA SU INTENCION", "es", ["SU.PA"]),
    ("Banco Santander, S.A.: recompra de acciones", "es", ["SAN.MC"]),
    ("BANCO SANTANDER, S.A.: RECOMPRA", "es", ["SAN.MC"]),
    ("BBVA e IBE suben; RWE baja", "es", ["BBVA.MC", "IBE.MC", "RWE.DE"]),
    ("ALFA LAVAL höjer utdelningen", "sv", ["ALFA.ST"]),
    ("Compra de SU.PA y de TEN.MI (ENXTPA: SAN)", "es", ["SAN.PA", "SU.PA", "TEN.MI"]),
    ("SU rises after results", "en", ["SU.PA"]),  # English: as before
])
def test_a_ticker_that_is_a_word_counts_only_with_its_market_outside_english(testo, lingua, attesi):
    assert simboli.collega(testo, PAROLE, lingua) == attesi


def test_a_fund_is_not_linked_by_the_name_of_its_house():
    etf = {"SXR8.DE": "iShares Core S&P 500 UCITS ETF USD (Acc)", "AMUN.PA": "Amundi S.A."}
    assert simboli.collega("iShares launches a bond fund", etf, "en") == []
    assert simboli.collega("Amundi, iShares Core S&P 500 UCITS ETF USD (Acc) compared", etf, "en") == ["AMUN.PA", "SXR8.DE"]
    assert simboli.collega("Flows into SXR8", etf, "en") == ["SXR8.DE"]


def test_the_other_languages_keep_their_rule_and_the_translation_uses_the_same():
    assert simboli.collega("ASML raises guidance", {"ASML.AS": "ASML Holding N.V."}) == ["ASML.AS"]
    assert prompt.verifica(["AD.AS", "ENI.MI"], "L'AD di Eni lascia", None, SEGUITI, "it") == ["ENI.MI"]
    assert set(nomi_it.NOMI) >= {s for s in SEGUITI if s.endswith(".MI")} - {"FCT.MI", "REY.MI"}
