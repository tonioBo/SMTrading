"""The two daily editions of the podcast (owner 09/12): 🇮🇹 Borsa Italiana at 18:00 Rome (after the 17:30 close) and
🇺🇸 Wall Street at 22:30 Rome (after the 22:00 close), each only on a trading day of its market and sent at most until
its `limite` (a worker that comes back later skips the day). Pure data."""

from dataclasses import dataclass
from datetime import time


@dataclass(frozen=True)
class Edizione:
    codice: str  # ita | usa
    nome: str  # «Borsa Italiana» | «Wall Street»
    bandiera: str
    mercati: tuple[str, ...]  # instrument markets of the edition (positions, fills, signals, news)
    calendario: str  # the market whose sessions decide the trading days
    ora: time  # Rome
    limite: time  # Rome: not sent after this
    indici: tuple[tuple[str, str], ...]  # (symbol of a tracking ETF, spoken name with its article, as read aloud)
    conti: tuple[str, ...]  # broker link kinds of the real-money accounts told in this edition
    seduta: str  # «la seduta di Piazza Affari»

    @property
    def programma(self) -> str:
        return f"SMTrading {self.nome}"


ITA = Edizione(
    codice="ita", nome="Borsa Italiana", bandiera="🇮🇹", mercati=("MTA",), calendario="MTA",
    ora=time(18, 0), limite=time(20, 0), indici=(("ETFMIB.MI", "il Futsi Mib"),),
    conti=("etoro_live", "t212_live"), seduta="la seduta di Piazza Affari")
USA = Edizione(
    codice="usa", nome="Wall Street", bandiera="🇺🇸", mercati=("NYSE", "NASDAQ"), calendario="NYSE",
    ora=time(22, 30), limite=time(22, 55),
    indici=(("SPY", "l'Esse e Pi cinquecento"), ("QQQ", "il Nasdaq cento"), ("DIA", "il Dow Jones")),
    conti=("alpaca_live",), seduta="la seduta di Wall Street")
EDIZIONI = {e.codice: e for e in (ITA, USA)}
