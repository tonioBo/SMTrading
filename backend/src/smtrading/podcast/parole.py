"""Numbers, money, percentages, dates and titles spoken in Italian: what the podcast's voice reads. The voice gets
words, never digits, so a figure is always read the way SMTrading wrote it (`1,6%` → «più uno virgola sei per cento»).
Pure functions."""

import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

_UNITA = ("zero", "uno", "due", "tre", "quattro", "cinque", "sei", "sette", "otto", "nove", "dieci", "undici",
          "dodici", "tredici", "quattordici", "quindici", "sedici", "diciassette", "diciotto", "diciannove")
_DECINE = ("", "", "venti", "trenta", "quaranta", "cinquanta", "sessanta", "settanta", "ottanta", "novanta")
_GIORNI = ("lunedì", "martedì", "mercoledì", "giovedì", "venerdì", "sabato", "domenica")
_MESI = ("gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto", "settembre", "ottobre",
         "novembre", "dicembre")
# currency → (singular, plural)
_VALUTE = {"EUR": ("euro", "euro"), "USD": ("dollaro", "dollari"), "GBP": ("sterlina", "sterline"),
           "CHF": ("franco svizzero", "franchi svizzeri")}
_SUFFISSI = re.compile(
    r"[,\s]+(inc\.?|incorporated|corp\.?|corporation|co\.?|company|ltd\.?|limited|plc|s\.?p\.?a\.?|n\.?v\.?|"
    r"s\.?a\.?|se|ag|holdings?|group|common stock|ordinary shares|class [a-c]|cl [a-c]|adr|ads)\b\.?",
    re.IGNORECASE)
_CIFRE = re.compile(r"\d")


def _sotto_mille(n: int) -> str:
    if n < 20:
        return _UNITA[n]
    if n < 100:
        d, u = divmod(n, 10)
        dec = _DECINE[d]
        if u == 0:
            return dec
        if u in (1, 8):  # ventuno, ventotto
            dec = dec[:-1]
        return dec + ("tré" if u == 3 else _UNITA[u])
    c, r = divmod(n, 100)
    head = "cento" if c == 1 else _UNITA[c] + "cento"
    if r == 0:
        return head
    if 80 <= r < 90:  # centottanta
        head = head[:-1]
    return head + _sotto_mille(r)


def intero(n: int) -> str:
    """A whole number in words; thousands and millions as separate words (easier for the voice)."""
    if n < 0:
        return "meno " + intero(-n)
    if n < 1000:
        return _sotto_mille(n)
    parts: list[str] = []
    milioni, resto = divmod(n, 1_000_000)
    if milioni:
        parts.append("un milione" if milioni == 1 else intero(milioni) + " milioni")
    migliaia, resto = divmod(resto, 1000)
    if migliaia:
        parts.append("mille" if migliaia == 1 else _sotto_mille(migliaia) + "mila")
    if resto:
        parts.append(_sotto_mille(resto))
    return " ".join(parts)


def decimale(v: Decimal, cifre: int) -> str:
    """|v| rounded to `cifre` decimals, «uno virgola sei»; trailing zeros dropped; a decimal part starting with
    zero read digit by digit («zero virgola zero cinque»)."""
    q = abs(v).quantize(Decimal(1).scaleb(-cifre), rounding=ROUND_HALF_UP) if cifre else abs(v).quantize(
        Decimal(1), rounding=ROUND_HALF_UP)
    whole, _, frac = f"{q:f}".partition(".")
    frac = frac.rstrip("0")
    text = intero(int(whole))
    if not frac:
        return text
    if frac.startswith("0"):
        return f"{text} virgola " + " ".join(_UNITA[int(c)] for c in frac)
    return f"{text} virgola {intero(int(frac))}"


def percentuale(v: Decimal, *, segno: bool = True) -> str:
    """«più uno virgola sei per cento»: one decimal from 1% up, two below; «zero per cento» without a sign."""
    cifre = 1 if abs(v) >= 1 else 2
    body = decimale(v, cifre)
    if body == "zero":
        return "zero per cento"
    if segno:
        body = ("più " if v > 0 else "meno ") + body
    return body + " per cento"


def soldi(v: Decimal, ccy: str | None) -> str:
    """An amount without sign: from 100 up rounded to the unit, below with the cents («dodici euro e quaranta»),
    below 1 in cents for the euro. Unknown currencies keep their code."""
    v = abs(v)
    one, many = _VALUTE.get(ccy or "", (ccy or "", ccy or ""))
    if v >= 100:
        n = int(v.quantize(Decimal(1), rounding=ROUND_HALF_UP))
        return f"{intero(n)} {many}".strip()
    cents = int((v * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    whole, c = divmod(cents, 100)
    if whole == 0 and c and ccy == "EUR":
        return f"{intero(c)} centesimi di euro"
    unit = one if whole == 1 else many
    head = f"{'un' if whole == 1 else intero(whole)} {unit}".strip()
    if whole == 1 and unit.startswith(("s", "z")):  # uno sterlina → una sterlina
        head = f"una {unit}"
    return f"{head} e {intero(c)}" if c else head


def quantita(q: Decimal) -> str:
    q = abs(q)
    if q < 1:
        return "una frazione di azione"
    if q == q.to_integral_value():
        n = int(q)
        return "un'azione" if n == 1 else f"{intero(n)} azioni"
    n = int(q.quantize(Decimal(1), rounding=ROUND_HALF_UP))
    return "circa un'azione" if n == 1 else f"circa {intero(n)} azioni"


def data_parlata(d: date) -> str:
    giorno = "primo" if d.day == 1 else intero(d.day)
    return f"{_GIORNI[d.weekday()]} {giorno} {_MESI[d.month - 1]}"


def nome_titolo(symbol: str, name: str | None) -> str:
    """How the voice names a title: the instrument's name without the legal suffixes («Motorola Solutions»);
    without a name the ticker without its market suffix, spelled when it is three letters or fewer (M S I)."""
    clean = (name or "").strip()
    if clean:
        prev = None
        while prev != clean:
            prev = clean
            clean = _SUFFISSI.sub("", clean).strip(" ,.-&")
        if clean:
            return clean
    base = symbol.split(".")[0].upper()
    if len(base) <= 3:
        return " ".join(base)
    return base.capitalize()


def ha_cifre(text: str) -> bool:
    return bool(_CIFRE.search(text))


# The real-money accounts' codes as the voice says them (E16: every voice read «REA» / «PANW» wrong).
CONTI_PARLATI = {"REA": "conto reale USA", "RIT": "conto reale Europa"}
_PREPOSIZIONI = {"su": "sul", "di": "del", "da": "dal", "a": "al", "in": "nel", "per": "per il", "con": "con il"}
_CONTO = re.compile(r"(?:\b(su|di|da|a|in|per|con)\s+)?(?<![\w.])(" + "|".join(CONTI_PARLATI) + r")(?![\w]|\.\w)",
                    re.IGNORECASE)
_INIZIO_FRASE = re.compile(r"(?:^|[.!?:;]\s+)$")


def _conto(m: re.Match) -> str:
    prep, codice = m.group(1), m.group(2)
    if codice != codice.upper():  # «Rea», «rit»: ordinary words, not our codes
        return m.group(0)
    nome = CONTI_PARLATI[codice]
    if prep:
        art = _PREPOSIZIONI[prep.lower()]
        return f"{art[0].upper() + art[1:] if prep[0].isupper() else art} {nome}"
    art = "Il" if _INIZIO_FRASE.search(m.string[:m.start()]) else "il"
    return f"{art} {nome}"


def sigle_per_esteso(testo: str, nomi: dict[str, str]) -> str:
    """The titles' tickers (`nomi`: symbol -> spoken name, as `nome_titolo`) and the accounts' codes (REA, RIT) in
    words, whole words only; any other capitals (USA, BCE) stay as written. Tickers of one or two letters («AI»,
    «MS») are left: too easy to take for an ordinary word in a model's sentence."""
    for sym in sorted((s for s in nomi if len(s.split(".")[0]) >= 3), key=len, reverse=True):
        testo = re.sub(r"(?<![\w.])" + re.escape(sym) + r"(?![\w]|\.\w)", lambda _m, n=nomi[sym]: n, testo)
    return _CONTO.sub(_conto, testo)
