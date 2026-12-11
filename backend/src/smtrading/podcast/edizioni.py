"""The two daily editions of the podcast (owner 09/12): 🇪🇺 Europa at 18:00 Rome (after the European closes, all by
17:30) and 🇺🇸 Wall Street at 22:30 Rome (after the 22:00 close), each only on a trading day of its calendar and sent at
most until its `limite` (a worker that comes back later skips the day). Pure data.

Owner 11/12: the real eToro account («Portafoglio Reale Europa») trades all the European markets, so the 18:00 edition
(born «Borsa Italiana») tells them all. Its `codice` stays «ita»: it is persisted (podcast_episodes.edizione and its
check constraint, the `podcast_ita` switch in app_settings, the `podcast.ita` job key, the voice service's edition)."""

from dataclasses import dataclass
from datetime import time


@dataclass(frozen=True)
class Edizione:
    codice: str  # ita (Europa) | usa: persisted, never renamed
    nome: str  # «Europa» | «Wall Street»
    bandiera: str
    mercati: tuple[str, ...]  # instrument markets of the edition (positions, fills, signals, news)
    calendario: str  # the market whose sessions decide the trading days
    ora: time  # Rome
    limite: time  # Rome: not sent after this
    indici: tuple[tuple[str, str], ...]  # (symbol of a tracking ETF, spoken name with its article, as read aloud)
    conti: tuple[str, ...]  # broker link kinds of the real-money accounts told in this edition
    seduta: str  # «la seduta delle borse europee»
    nome_parlato: str  # the edition named in the other edition's closing line: «l'Europa» | «Wall Street»
    ambito: str  # «sui mercati europei» | «su questo mercato»: where the positions are counted, spoken
    suffissi: tuple[str, ...] = ()  # Yahoo suffixes of its symbols (a news symbol not in the catalog); () = none

    @property
    def programma(self) -> str:
        return f"SMTrading {self.nome}"


EUROPA_MERCATI = ("MTA", "XETRA", "EURONEXT_PARIS", "EURONEXT_AMSTERDAM", "EURONEXT_BRUSSELS", "EURONEXT_LISBON",
                  "EURONEXT_DUBLIN", "MADRID", "SIX", "VIENNA", "HELSINKI", "STOCKHOLM", "OSLO", "COPENHAGEN")
EUROPA_SUFFISSI = (".MI", ".DE", ".PA", ".AS", ".BR", ".LS", ".IR", ".MC", ".SW", ".VI", ".HE", ".ST", ".OL", ".CO")

ITA = Edizione(  # 🇪🇺 Europa (code «ita» kept: persisted)
    codice="ita", nome="Europa", bandiera="🇪🇺", mercati=EUROPA_MERCATI, calendario="MTA",
    ora=time(18, 0), limite=time(20, 0),
    indici=(("ETFMIB.MI", "il Futsi Mib"), ("EXS1.DE", "il Dax"), ("EXW1.DE", "l'Euro Stocks cinquanta")),
    conti=("etoro_live", "t212_live"), seduta="la seduta delle borse europee", nome_parlato="l'Europa",
    ambito="sui mercati europei", suffissi=EUROPA_SUFFISSI)
USA = Edizione(
    codice="usa", nome="Wall Street", bandiera="🇺🇸", mercati=("NYSE", "NASDAQ"), calendario="NYSE",
    ora=time(22, 30), limite=time(22, 55),
    indici=(("SPY", "l'Esse e Pi cinquecento"), ("QQQ", "il Nasdaq cento"), ("DIA", "il Dow Jones")),
    conti=("alpaca_live",), seduta="la seduta di Wall Street", nome_parlato="Wall Street",
    ambito="su questo mercato")
EDIZIONI = {e.codice: e for e in (ITA, USA)}
