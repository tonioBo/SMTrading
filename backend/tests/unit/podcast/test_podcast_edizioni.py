"""The European edition (owner 11/12: the real eToro account, «Portafoglio Reale Europa», trades all the European
markets): its markets, indices and spoken copy; the code stays «ita» (persisted: episodes, switches, job keys)."""

from datetime import time

from smtrading.podcast.edizioni import EDIZIONI, ITA, USA
from smtrading.podcast.fatti import news_market_ok

EUROPA = ("MTA", "XETRA", "EURONEXT_PARIS", "EURONEXT_AMSTERDAM", "EURONEXT_BRUSSELS", "EURONEXT_LISBON",
          "EURONEXT_DUBLIN", "MADRID", "SIX", "VIENNA", "HELSINKI", "STOCKHOLM", "OSLO", "COPENHAGEN")


def test_europe_edition_identity_and_stable_code():
    assert ITA.codice == "ita" and EDIZIONI["ita"] is ITA
    assert (ITA.nome, ITA.programma, ITA.bandiera) == ("Europa", "SMTrading Europa", "🇪🇺")
    assert ITA.seduta == "la seduta delle borse europee"
    assert (ITA.ora, ITA.limite, ITA.calendario) == (time(18, 0), time(20, 0), "MTA")
    assert ITA.conti == ("etoro_live", "t212_live")


def test_europe_edition_covers_every_european_market():
    assert set(ITA.mercati) == set(EUROPA)
    assert "XETRA" in ITA.mercati and "EURONEXT_PARIS" in ITA.mercati  # a fill / position / signal there is told
    assert not set(ITA.mercati) & set(USA.mercati)


def test_europe_edition_indices_spoken_names():
    assert ITA.indici == (("ETFMIB.MI", "il Futsi Mib"), ("EXS1.DE", "il Dax"),
                          ("EXW1.DE", "l'Euro Stocks cinquanta"))


def test_news_by_market_or_by_suffix():
    assert news_market_ok(ITA, "SAP.DE", "utili", "XETRA")
    assert not news_market_ok(USA, "SAP.DE", "utili", "XETRA")
    # not in the catalog (no market): the Yahoo suffix decides
    for sym in ("SAP.DE", "MC.PA", "ASML.AS", "NESN.SW", "ENI.MI", "NOVO-B.CO", "EQNR.OL"):
        assert news_market_ok(ITA, sym, "utili", None), sym
        assert not news_market_ok(USA, sym, "utili", None), sym
    assert news_market_ok(USA, "AAPL", "utili", None) and not news_market_ok(ITA, "AAPL", "utili", None)
    assert news_market_ok(ITA, None, "macro", None) and news_market_ok(USA, None, "mercato_generale", None)
    assert not news_market_ok(ITA, None, "utili", None)
