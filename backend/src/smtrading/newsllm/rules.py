"""What the code decides on top of the model's card (pure).

- `rule_grave`: the «grave» flag computed in code (spike round 2: with the model's own flag, «model OR rule» found 6
  of the 7 grave cases with no false alarm). Keywords in English and Italian on the headline; a few soft words
  («warning», «slashes», «plunges») count only when the model read the news as negative; a negative guidance,
  capital or legal news on a verified symbol counts without a keyword.
- `verify_symbol`: the symbol the model named freely is kept only when it is one of the provider's tags (a tag with
  the same base keeps its suffix: STLA → STLA.MI), or when it is in the catalog and the headline cites it (its ticker
  as a word, or the company's name). An invented ticker (Ducommun → DUK, Duke Energy) is dropped: no alert ever
  goes to a title the headline does not talk about.
"""

import re

from smtrading.newsllm.prompt import Card

# every alternative starts at a word boundary («supercharged», «discharged», «unhalted» are not grave)
GRAVE_KW = re.compile(
    r"\b(?:downgrad|cuts? .{0,40}\bto (underperform|underweight|sell|neutral|hold|equal[- ]weight|market perform)"
    r"|profit warning|(cuts?|lowers?|slash\w*|trims?|withdraws?) .{0,30}(guidance|outlook|forecast)"
    r"|investigat|probe\b|subpoena|charged\b|fraud|bankrupt|chapter 11|insolven|delist|halted\b|suspend"
    r"|public offering|share offering|dilut|capital raise|rights issue"
    r"|taglia (le )?(stime|guidance)|abbassa (le )?(stime|guidance)|indagin|aumento di capitale|sospes|fallimento|frode"
    r"|declass|bocciat|bancarotta|insolvenza)", re.IGNORECASE)
# only with direzione = negativa (spike: «BNP Paribas Sends Brutal Warning on Tesla Stock» had no keyword)
SOFT_KW = re.compile(r"\bwarn(ing|s)?\b|\bbrutal\b|\bslash\w*|\bplung\w*|\btumbl\w*|\bcrolla|\bcrollo\b", re.IGNORECASE)
GRAVE_TIPI = frozenset({"stime_guidance", "capitale_dividendi", "legale_regolatorio"})

# English words that are also tickers: never a citation by themselves
COMMON_WORDS = frozenset({
    "A", "AI", "ALL", "AN", "AND", "ARE", "AS", "AT", "BE", "BIG", "BY", "CAN", "CAR", "CEO", "DO", "EU", "FOR",
    "GO", "HAS", "IN", "IS", "IT", "LOW", "MAN", "NEW", "NOW", "OF", "ON", "ONE", "OPEN", "OR", "OUT", "SO", "THE",
    "TO", "TWO", "UK", "UP", "US", "USA", "WAY", "WELL", "WIN", "YOU",
})
# first words of company names too common to cite the company alone
GENERIC_WORDS = frozenset({
    "bank", "first", "american", "general", "united", "national", "global", "international", "energy", "capital",
    "financial", "health", "digital", "new", "power", "royal", "china", "us", "west", "east", "north", "south",
    "banca", "banco", "credit", "trust", "group", "real", "public", "great", "western", "eastern", "pacific",
    "atlantic", "standard", "federal", "southern", "northern", "data", "technologies", "technology", "air",
})
_SUFFIXES = frozenset({
    "inc", "incorporated", "corp", "corporation", "co", "company", "ltd", "limited", "plc", "spa", "s", "p", "a",
    "nv", "sa", "ag", "se", "group", "holding", "holdings", "the", "class", "b", "c", "adr", "llc", "lp", "oyj",
    "ab", "asa", "as", "n", "v",
})


def rule_grave(title: str, card: Card, verified: str | None) -> bool:
    neg = card.direzione == "negativa"
    if GRAVE_KW.search(title):
        return True
    if neg and SOFT_KW.search(title):
        return True
    return bool(neg and verified and card.tipo in GRAVE_TIPI)


def name_core(name: str) -> str:
    """The company's name without punctuation and corporate suffixes, lowercase («Intesa Sanpaolo S.p.A.» →
    «intesa sanpaolo»)."""
    words = re.sub(r"[^\w\s]", " ", (name or "").lower()).split()
    while words and words[-1] in _SUFFIXES:
        words.pop()
    if words and words[0] == "the":
        words = words[1:]
    return " ".join(words)


def _word_in(text: str, phrase: str, flags: int = 0) -> bool:
    return re.search(rf"(?<![\w.]){re.escape(phrase)}(?![\w])", text, flags) is not None


def cited(title: str, symbol: str, name: str | None) -> bool:
    """True when the headline cites the instrument: its ticker (base, before the suffix) as a whole word, written
    as a ticker (upper case, not a common English word), or its name (the whole core, or its first word when
    distinctive)."""
    base = symbol.split(".")[0]
    if len(base) >= 2 and base not in COMMON_WORDS and _word_in(title, base):
        return True
    core = name_core(name or "")
    if not core:
        return False
    low = title.lower()
    if _word_in(low, core):
        return True
    first = core.split()[0]
    return len(first) >= 4 and first not in GENERIC_WORDS and _word_in(low, first)


def verify_symbol(model_symbol: str | None, tags: list[str], title: str, catalog: dict[str, str]) -> str | None:
    """The verified symbol, or None. `catalog`: the candidate symbols found in the catalog (the model's symbol and
    the same + «.MI») → the instrument's name."""
    if not model_symbol:
        return None
    sym = model_symbol.strip().upper()
    upper_tags = [t.strip().upper() for t in tags if t and t.strip()]
    if sym in upper_tags:
        return sym
    for t in upper_tags:
        if "." in t and t.split(".")[0] == sym:
            return t
    for cand in (sym, f"{sym}.MI"):
        if cand in catalog and cited(title, cand, catalog[cand]):
            return cand
    return None


def candidates(model_symbol: str | None) -> list[str]:
    """The symbols to look up in the catalog for `verify_symbol`."""
    if not model_symbol:
        return []
    sym = model_symbol.strip().upper()
    return [sym] if sym.endswith(".MI") else [sym, f"{sym}.MI"]
